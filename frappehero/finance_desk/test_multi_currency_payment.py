# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

import unittest
from decimal import Decimal
from pathlib import Path

from frappehero.finance_desk.multi_currency_payment_logic import (
	MultiCurrencyPaymentError,
	calculate_taxes,
	header_account,
	paid_and_received,
	party_side_amount,
	payment_type_for,
	prepare_payment,
	spans_accounts,
)

PACKAGE = Path(__file__).resolve().parent


def _payment(**overrides):
	payment = {
		"party_type": "Supplier",
		"party": "Acme",
		"company_currency": "PHP",
		"payment_currency": "USD",
		"payment_exchange_rate": 56,
		"bank_account": "Bank USD",
		"gain_loss_account": "Exchange Gain/Loss",
		"cost_center": "Main",
	}
	payment.update(overrides)
	return payment


def _invoice(
	name,
	currency,
	account,
	allocated,
	outstanding=None,
	booked_rate=1,
	payment_rate=1,
	doctype="Purchase Invoice",
):
	return {
		"account": account,
		"account_currency": currency,
		"reference_doctype": doctype,
		"reference_name": name,
		"invoice_currency": currency,
		"outstanding_amount": outstanding if outstanding is not None else allocated,
		"allocated_amount": allocated,
		"booked_rate": booked_rate,
		"payment_rate": payment_rate,
	}


def _balanced(accounts):
	debit = sum((Decimal(str(row["debit"])) for row in accounts), Decimal(0))
	credit = sum((Decimal(str(row["credit"])) for row in accounts), Decimal(0))
	return debit, credit


class TestMultiCurrencyPayment(unittest.TestCase):
	def test_usd_bank_clears_usd_php_and_eur_invoices(self):
		result = prepare_payment(
			_payment(paid_amount=892.86),
			[
				_invoice("PINV-USD", "USD", "Creditors USD", 500, booked_rate=55, payment_rate=56),
				_invoice("PINV-PHP", "PHP", "Creditors PHP", 10000, booked_rate=1, payment_rate=1),
				_invoice("PINV-EUR", "EUR", "Creditors EUR", 200, booked_rate=58, payment_rate=60),
			],
		)
		self.assertEqual(result["payment_type"], "Pay")
		self.assertEqual(result["multi_currency"], 1)
		self.assertEqual(
			[row["payment_amount"] for row in result["allocations"]],
			[500, 178.57, 214.29],
		)
		self.assertEqual(result["allocated_amount"], 892.86)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(result["paid_amount"], 892.86)
		self.assertEqual(result["base_paid_amount"], 50000.16)
		self.assertEqual(result["exchange_gain_loss"], -900.16)
		party = [row for row in result["accounts"] if row["reference_name"]]
		self.assertEqual(
			[
				(row["account"], row["debit_in_account_currency"], row["exchange_rate"], row["debit"])
				for row in party
			],
			[
				("Creditors USD", 500, 55, 27500),
				("Creditors PHP", 10000, 1, 10000),
				("Creditors EUR", 200, 58, 11600),
			],
		)
		self.assertTrue(all(row["credit"] == 0 for row in party))
		gain = next(row for row in result["accounts"] if row["account"] == "Exchange Gain/Loss")
		self.assertEqual(gain["debit"], 900.16)
		self.assertEqual(gain["cost_center"], "Main")
		bank = result["accounts"][-1]
		self.assertEqual(bank["account"], "Bank USD")
		self.assertEqual(bank["account_currency"], "USD")
		self.assertEqual(bank["credit_in_account_currency"], 892.86)
		self.assertEqual(bank["exchange_rate"], 56)
		self.assertEqual(bank["credit"], 50000.16)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_same_currency_payment_has_no_gain_or_loss(self):
		result = prepare_payment(
			_payment(paid_amount=100),
			[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=56, payment_rate=56)],
		)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertEqual([row["account"] for row in result["accounts"]], ["Creditors USD", "Bank USD"])
		self.assertEqual(result["accounts"][0]["debit"], 5600)
		self.assertEqual(result["accounts"][1]["credit"], 5600)
		self.assertIsNone(result["advance"])

	def test_company_currency_payment_is_not_multi_currency(self):
		result = prepare_payment(
			_payment(
				company_currency="USD",
				payment_currency="USD",
				payment_exchange_rate=1,
				bank_account="Bank USD",
				paid_amount=100,
			),
			[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=1, payment_rate=1)],
		)
		self.assertEqual(result["multi_currency"], 0)
		self.assertEqual(result["accounts"][0]["debit"], 100)
		self.assertEqual(result["accounts"][1]["credit"], 100)

	def test_booked_rate_difference_is_a_supplier_loss(self):
		result = prepare_payment(
			_payment(paid_amount=100),
			[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=50, payment_rate=56)],
		)
		self.assertEqual(result["exchange_gain_loss"], -600)
		self.assertEqual(result["accounts"][0]["debit"], 5000)
		self.assertEqual(result["accounts"][0]["exchange_rate"], 50)
		gain = result["accounts"][1]
		self.assertEqual(gain["debit"], 600)
		self.assertEqual(gain["debit_in_account_currency"], 600)
		self.assertEqual(result["accounts"][2]["credit"], 5600)

	def test_customer_receipt_reverses_the_sides(self):
		result = prepare_payment(
			_payment(party_type="Customer", party="Northwind", paid_amount=100),
			[
				_invoice(
					"SINV-USD",
					"USD",
					"Debtors USD",
					100,
					booked_rate=50,
					payment_rate=56,
					doctype="Sales Invoice",
				)
			],
		)
		self.assertEqual(result["payment_type"], "Receive")
		self.assertEqual(result["exchange_gain_loss"], 600)
		party = result["accounts"][0]
		self.assertEqual(party["credit_in_account_currency"], 100)
		self.assertEqual(party["credit"], 5000)
		self.assertEqual(party["debit"], 0)
		self.assertEqual(result["accounts"][1]["credit"], 600)
		bank = result["accounts"][-1]
		self.assertEqual(bank["debit_in_account_currency"], 100)
		self.assertEqual(bank["debit"], 5600)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_matching_bank_currency_uses_the_invoice_amount(self):
		result = prepare_payment(
			_payment(paid_amount=500),
			[_invoice("PINV-USD", "USD", "Creditors USD", 500, booked_rate=55, payment_rate=70)],
		)
		self.assertEqual(result["allocations"][0]["payment_amount"], 500)
		self.assertEqual(result["allocations"][0]["payment_rate"], 70)

	def test_blank_paid_amount_uses_the_allocated_total(self):
		result = prepare_payment(
			_payment(),
			[_invoice("PINV-USD", "USD", "Creditors USD", 40, booked_rate=56, payment_rate=56)],
		)
		self.assertEqual(result["paid_amount"], 40)
		self.assertEqual(result["unallocated_amount"], 0)

	def test_amount_above_the_allocation_is_an_advance(self):
		result = prepare_payment(
			_payment(
				paid_amount=150,
				advance_account="Creditors USD",
				advance_account_currency="USD",
			),
			[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=56, payment_rate=56)],
		)
		self.assertEqual(result["unallocated_amount"], 50)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertEqual(
			result["advance"],
			{
				"account": "Creditors USD",
				"account_currency": "USD",
				"amount": 50,
				"exchange_rate": 56,
				"base": 2800,
			},
		)
		advance = next(row for row in result["accounts"] if row["is_advance"] == "Yes")
		self.assertEqual(advance["account"], "Creditors USD")
		self.assertEqual(advance["debit_in_account_currency"], 50)
		self.assertEqual(advance["reference_name"], "")
		self.assertEqual(advance["party"], "Acme")
		bank = result["accounts"][-1]
		self.assertEqual(bank["credit_in_account_currency"], 150)
		self.assertEqual(bank["credit"], 8400)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_advance_in_a_third_currency_leaves_the_rounding_on_gain_or_loss(self):
		result = prepare_payment(
			_payment(
				paid_amount=150,
				advance_account="Creditors EUR",
				advance_account_currency="EUR",
				advance_exchange_rate=60,
			),
			[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=56, payment_rate=56)],
		)
		self.assertEqual(result["advance"]["amount"], 46.67)
		self.assertEqual(result["advance"]["base"], 2800.2)
		gain = next(row for row in result["accounts"] if row["account"] == "Exchange Gain/Loss")
		self.assertEqual(gain["credit"], 0.2)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_company_currency_account_posts_at_one(self):
		result = prepare_payment(
			_payment(paid_amount=100),
			[_invoice("PINV-PHP", "PHP", "Creditors PHP", 5600, booked_rate=58, payment_rate=4)],
		)
		row = result["allocations"][0]
		self.assertEqual(row["booked_rate"], 1)
		self.assertEqual(row["payment_rate"], 1)
		self.assertEqual(row["payment_amount"], 100)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertEqual(result["accounts"][0]["debit"], 5600)

	def test_over_allocation_is_rejected(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_payment(paid_amount=101),
				[
					_invoice(
						"PINV-USD",
						"USD",
						"Creditors USD",
						101,
						outstanding=100,
						booked_rate=56,
						payment_rate=56,
					)
				],
			)
		self.assertIn("cannot be greater than outstanding 100", str(caught.exception))

	def test_duplicate_invoice_is_rejected(self):
		row = _invoice(
			"PINV-USD", "USD", "Creditors USD", 10, outstanding=20, booked_rate=56, payment_rate=56
		)
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(_payment(paid_amount=20), [row, dict(row)])
		self.assertIn("already on this payment", str(caught.exception))

	def test_invoice_allocation_computes_the_account_amount(self):
		row = _invoice("PINV-EUR", "EUR", "Creditors PHP", 200, booked_rate=58, payment_rate=60)
		row["account_currency"] = "PHP"
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_invoice_amount"], 200)
		self.assertEqual(allocation["allocated_amount"], 11600)
		self.assertEqual(allocation["invoice_booked_rate"], 58)
		self.assertEqual(allocation["payment_amount"], 214.29)
		party = result["accounts"][0]
		self.assertEqual(party["debit_in_account_currency"], 11600)
		self.assertEqual(party["exchange_rate"], 1)
		self.assertEqual(party["debit"], 11600)
		self.assertEqual(result["paid_amount"], 214.29)
		self.assertEqual(result["exchange_gain_loss"], -400.24)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_invoice_allocation_wins_over_the_account_amount(self):
		row = _invoice(
			"PINV-EUR", "EUR", "Creditors PHP", 999, outstanding=200, booked_rate=58, payment_rate=60
		)
		row["account_currency"] = "PHP"
		row["allocated_invoice_amount"] = 100
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_invoice_amount"], 100)
		self.assertEqual(allocation["allocated_amount"], 5800)
		self.assertEqual(allocation["payment_amount"], 107.14)

	def test_allocated_amount_converts_to_invoice_currency(self):
		row = _invoice(
			"PINV-EUR", "EUR", "Creditors PHP", 11600, outstanding=200, booked_rate=58, payment_rate=60
		)
		row["account_currency"] = "PHP"
		row["allocation_basis"] = "Account"
		row["allocated_invoice_amount"] = 1
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_invoice_amount"], 200)
		self.assertEqual(allocation["allocated_amount"], 11600)
		self.assertEqual(allocation["payment_amount"], 214.29)
		self.assertEqual(result["accounts"][0]["debit"], 11600)

	def test_allocated_amount_keeps_the_typed_account_figure(self):
		row = _invoice(
			"PINV-EUR", "EUR", "Creditors PHP", 10000, outstanding=200, booked_rate=58, payment_rate=60
		)
		row["account_currency"] = "PHP"
		row["allocation_basis"] = "Account"
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_invoice_amount"], 172.41)
		self.assertEqual(allocation["allocated_amount"], 10000)
		self.assertEqual(allocation["payment_amount"], 184.73)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_paying_amount_converts_into_the_invoice_currency(self):
		row = _invoice(
			"PINV-EUR", "EUR", "Creditors PHP", 0, outstanding=200, booked_rate=58, payment_rate=60
		)
		row["account_currency"] = "PHP"
		row["allocation_basis"] = "Payment"
		row["payment_amount"] = 214.29
		row["allocated_invoice_amount"] = 0
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["payment_amount"], 214.29)
		self.assertEqual(allocation["allocated_invoice_amount"], 200)
		self.assertEqual(allocation["allocated_amount"], 11600)
		self.assertEqual(result["exchange_gain_loss"], -400.24)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_party_amount_converts_into_the_invoice_currency(self):
		row = _invoice(
			"PINV-USD", "USD", "Creditors USD", 33000, outstanding=559, booked_rate=66, payment_rate=66
		)
		row["account_currency"] = "USD"
		row["party_currency"] = "PHP"
		row["party_exchange_rate"] = 1
		row["allocation_basis"] = "Account"
		row["allocated_invoice_amount"] = 1
		result = prepare_payment(_payment(paid_amount=500), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["party_amount"], 33000)
		self.assertEqual(allocation["allocated_invoice_amount"], 500)
		self.assertEqual(allocation["allocated_amount"], 500)

	def test_invoice_amount_converts_into_the_party_currency(self):
		row = _invoice(
			"PINV-USD", "USD", "Creditors USD", 1, outstanding=559, booked_rate=66, payment_rate=66
		)
		row["account_currency"] = "USD"
		row["party_currency"] = "PHP"
		row["party_exchange_rate"] = 1
		row["allocated_invoice_amount"] = 500
		result = prepare_payment(_payment(paid_amount=500), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_invoice_amount"], 500)
		self.assertEqual(allocation["party_amount"], 33000)
		self.assertEqual(allocation["allocated_amount"], 500)

	def test_allocated_amount_converts_through_a_third_currency(self):
		row = _invoice(
			"PINV-EUR", "EUR", "Creditors USD", 200, outstanding=200, booked_rate=58, payment_rate=60
		)
		row["account_currency"] = "USD"
		row["account_exchange_rate"] = 56
		row["allocation_basis"] = "Account"
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_amount"], 200)
		self.assertEqual(allocation["allocated_invoice_amount"], 193.1)
		self.assertEqual(allocation["booked_rate"], 56)
		self.assertEqual(result["accounts"][0]["debit"], 11200)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_third_currency_account_uses_its_own_rate(self):
		row = _invoice("PINV-EUR", "EUR", "Creditors USD", 200, booked_rate=58, payment_rate=60)
		row["account_currency"] = "USD"
		row["account_exchange_rate"] = 56
		result = prepare_payment(_payment(), [row])
		allocation = result["allocations"][0]
		self.assertEqual(allocation["allocated_invoice_amount"], 200)
		self.assertEqual(allocation["allocated_amount"], 207.14)
		self.assertEqual(allocation["booked_rate"], 56)
		party = result["accounts"][0]
		self.assertEqual(party["debit_in_account_currency"], 207.14)
		self.assertEqual(party["debit"], 11599.84)
		self.assertEqual(_balanced(result["accounts"])[0], _balanced(result["accounts"])[1])

	def test_short_payment_is_rejected(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_payment(paid_amount=90),
				[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=56, payment_rate=56)],
			)
		self.assertIn("less than the allocated total 100", str(caught.exception))

	def test_advance_account_is_required_when_the_paid_amount_is_higher(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_payment(paid_amount=150),
				[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=56, payment_rate=56)],
			)
		self.assertIn("Choose an advance account", str(caught.exception))

	def test_rate_difference_needs_a_gain_or_loss_account(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_payment(paid_amount=100, gain_loss_account="", cost_center=""),
				[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=50, payment_rate=56)],
			)
		self.assertIn("exchange gain/loss account", str(caught.exception))

	def test_supplier_cannot_allocate_a_sales_invoice(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_payment(paid_amount=10),
				[
					_invoice(
						"SINV-1",
						"USD",
						"Debtors USD",
						10,
						booked_rate=56,
						payment_rate=56,
						doctype="Sales Invoice",
					)
				],
			)
		self.assertIn("allocates Purchase Invoices", str(caught.exception))

	def test_negative_allocation_is_rejected(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_payment(paid_amount=10),
				[
					_invoice(
						"PINV-USD",
						"USD",
						"Creditors USD",
						-10,
						outstanding=10,
						booked_rate=56,
						payment_rate=56,
					)
				],
			)
		self.assertIn("cannot be negative", str(caught.exception))

	def test_payment_type_follows_the_party(self):
		self.assertEqual(payment_type_for(" Customer "), "Receive")
		self.assertEqual(payment_type_for("Supplier"), "Pay")
		with self.assertRaises(MultiCurrencyPaymentError):
			payment_type_for("Employee")

	def test_one_party_account_stays_with_payment_entry(self):
		self.assertFalse(spans_accounts("Creditors USD", ["Creditors USD"]))
		self.assertFalse(spans_accounts("", ["Creditors USD"]))
		self.assertTrue(spans_accounts("Creditors USD", ["Creditors USD", "Creditors PHP"]))
		self.assertTrue(spans_accounts("Creditors PHP", ["Creditors USD"]))
		self.assertEqual(header_account("Creditors PHP", ["Creditors USD", "Creditors PHP"]), "Creditors PHP")
		self.assertEqual(header_account("Creditors PHP", ["Creditors USD", "Creditors EUR"]), "Creditors USD")
		self.assertEqual(header_account("", []), "")
		self.assertEqual(
			party_side_amount(
				"Creditors USD",
				[
					{"account": "Creditors USD", "allocated_amount": 100},
					{"account": "Creditors EUR", "allocated_amount": 50},
				],
				{"account": "Creditors USD", "amount": 20},
			),
			120,
		)
		self.assertEqual(paid_and_received("Pay", 892.86, "USD", "USD", 500), (892.86, 892.86))
		self.assertEqual(paid_and_received("Pay", 892.86, "USD", "PHP", 10000), (892.86, 10000))
		self.assertEqual(paid_and_received("Receive", 892.86, "USD", "EUR", 200), (200, 892.86))

	def test_payment_entry_owns_the_multi_currency_voucher(self):
		hooks = (PACKAGE.parent / "hooks.py").read_text()
		install = (PACKAGE.parent / "install.py").read_text()
		controller = (PACKAGE / "payment_entry.py").read_text()
		script = (PACKAGE.parent / "public" / "js" / "payment_entry_multi.js").read_text()
		self.assertIn('"Payment Entry": "frappehero.finance_desk.payment_entry.PaymentEntry"', hooks)
		self.assertIn("public/js/payment_entry_multi.js", hooks)
		self.assertIn("frappehero.finance_desk.multi_currency_payment.apply_to_payment", hooks)
		self.assertNotIn("Hero Multi Currency Payment", hooks)
		for fieldname in (
			"hero_multi_account",
			"hero_account",
			"hero_account_currency",
			"hero_allocated_invoice_amount",
			"hero_allocated_account_amount",
			"hero_allocation_basis",
			"hero_booked_rate",
			"hero_payment_rate",
			"hero_payment_currency",
			"hero_bank_amount",
		):
			self.assertIn(f'"{fieldname}"', install)
		self.assertIn("Hero Multi Currency Payment", install)
		self.assertIn("def build_gl_map", controller)
		self.assertIn("def make_gl_entries", controller)
		self.assertIn("merge_entries", controller)
		self.assertIn("make_reverse_gl_entries", controller)
		self.assertIn("_apply_tax_withholding", controller)
		self.assertIn("add_regional_gl_entries", controller)
		self.assertNotIn("make_exchange_gain_loss_journal(", controller)
		allocation = (PACKAGE / "multi_currency_payment.py").read_text()
		self.assertNotIn("Deductions and taxes stay on a payment that uses one account.", allocation)
		self.assertIn("is_exchange_gain_loss", allocation)
		self.assertIn('"taxes"', allocation)
		self.assertIn("cheque.validate_payment", hooks)
		self.assertIn("Get Outstanding Invoices", script)
		self.assertIn("outstanding_invoices", script)
		self.assertNotIn('hero_allocation_basis = "Payment"', script)
		self.assertIn('hero_allocation_basis = "Invoice"', script)
		self.assertIn("hide_calculated_amounts", script)
		self.assertIn("SHOWN_REFERENCE_FIELDS", script)
		hidden_fields = script.split("HIDDEN_REFERENCE_FIELDS = [", 1)[1].split("];", 1)[0]
		shown_fields = script.split("SHOWN_REFERENCE_FIELDS = [", 1)[1].split("];", 1)[0]
		self.assertNotIn('"allocated_amount"', hidden_fields)
		self.assertNotIn('"exchange_rate"', hidden_fields)
		self.assertIn('"allocated_amount"', shown_fields)
		self.assertIn('"exchange_rate"', shown_fields)
		reference_fields = install.split("def ensure_payment_reference_fields", 1)[1].split("\ndef ", 1)[0]
		hidden_standard = reference_fields.split("for fieldname in (", 1)[1].split("):", 1)[0]
		self.assertNotIn('"allocated_amount"', hidden_standard)
		self.assertNotIn('"exchange_rate"', hidden_standard)
		self.assertIn('("allocated_amount", "exchange_rate")', reference_fields)
		self.assertIn('"in_list_view", "1"', reference_fields)
		self.assertIn("_drop_payment_reference_setter", reference_fields)
		self.assertIn("function convert_allocation", script)
		self.assertIn("function write_allocation", script)
		self.assertIn("_hero_ref_fill", script)
		self.assertIn("_hero_convert", script)
		self.assertIn("function is_draft", script)
		self.assertNotIn("update_docfield_property", script)
		account_field = install.split('"hero_allocated_account_amount"', 1)[1].split('"hero_booked_rate"', 1)[
			0
		]
		self.assertIn('"read_only": 1', account_field)
		self.assertIn('"hidden": 1', account_field)
		bank_amount = install.split('"hero_bank_amount"', 1)[1].split('"hero_allocation_basis"', 1)[0]
		self.assertIn('"hidden": 1', bank_amount)
		self.assertIn('"read_only": 1', bank_amount)
		self.assertNotIn("Allocated (Paying Currency)", install)
		self.assertIn("ensure_payment_reference_fields", install)
		self.assertIn('"Payment Entry Reference"', install)
		self.assertIn('"account"', install)
		self.assertFalse((PACKAGE / "doctype" / "hero_multi_currency_payment").exists())
		self.assertFalse((PACKAGE / "doctype" / "hero_multi_currency_allocation").exists())


class TestTaxesAndDeductions(unittest.TestCase):
	"""Taxes, deductions, and exchange differences stay on separate ledger lines."""

	def test_php_customer_receipt_has_no_tax_or_exchange_line(self):
		result = prepare_payment(
			_customer(payment_currency="PHP", payment_exchange_rate=1, bank_account="Bank PHP", paid_amount=1000),
			[_php_invoice("SINV-PHP", 1000)],
		)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(result["difference_amount"], 0)
		self.assertEqual([row["account"] for row in result["accounts"]], ["Debtors PHP", "Bank PHP"])
		self.assertEqual(result["accounts"][0]["credit"], 1000)
		self.assertEqual(result["accounts"][-1]["debit"], 1000)
		self.assert_ledger(result)

	def test_php_supplier_payment_has_no_tax_or_exchange_line(self):
		result = prepare_payment(
			_payment(
				payment_currency="PHP",
				payment_exchange_rate=1,
				bank_account="Bank PHP",
				paid_amount=1000,
			),
			[_php_invoice("PINV-PHP", 1000, doctype="Purchase Invoice", account="Creditors PHP")],
		)
		self.assertEqual(result["accounts"][0]["debit"], 1000)
		self.assertEqual(result["accounts"][-1]["credit"], 1000)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_usd_invoice_on_a_php_receivable_books_the_historical_value(self):
		result = prepare_payment(
			_customer(paid_amount=100, payment_exchange_rate=60),
			[_usd_on_php("SINV-USD", 100, booked=58, payment=60)],
		)
		party = result["accounts"][0]
		self.assertEqual(party["credit_in_account_currency"], 5800)
		self.assertEqual(party["credit"], 5800)
		self.assertEqual(party["reference_name"], "SINV-USD")
		self.assertEqual(result["exchange_gain_loss"], 200)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assert_ledger(result)

	def test_usd_invoice_on_a_php_payable_books_the_historical_value(self):
		result = prepare_payment(
			_payment(paid_amount=100, payment_exchange_rate=60),
			[_usd_on_php("PINV-USD", 100, booked=58, payment=60, doctype="Purchase Invoice", account="Creditors PHP")],
		)
		self.assertEqual(result["accounts"][0]["debit"], 5800)
		self.assertEqual(result["exchange_gain_loss"], -200)
		self.assert_ledger(result)

	def test_five_invoice_receipt_with_gross_creditable_withholding_tax(self):
		result = prepare_payment(
			_customer(paid_amount=7610, payment_exchange_rate="64.15", taxes=[_cwt(1000)]),
			_five_invoices(),
		)
		self.assertEqual(result["paid_amount"], 7610)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(result["difference_amount"], 0)
		self.assertEqual(result["exchange_gain_loss"], 39572)
		self.assertEqual(result["base_paid_amount"], 488181.5)
		self.assertEqual(result["exclusive_tax_base"], -1000)
		self.assertEqual(_party_base(result), Decimal("448609.50"))
		bank = _net(result, "BDO USD")
		self.assertEqual(bank["debit"] - bank["credit"], Decimal("487181.50"))
		self.assertEqual(bank["debit_ccy"] - bank["credit_ccy"], Decimal("7594.41"))
		tax = _single(result, "Creditable Tax Withheld")
		self.assertEqual(tax["debit"], 1000)
		self.assertEqual(tax["reference_name"], "")
		self.assertEqual(len([row for row in result["accounts"] if row["account"] == "Exchange Gain/Loss"]), 1)
		self.assert_ledger(result)
		self.assert_no_tax_on_the_invoice(result)

	def test_entering_the_net_bank_amount_is_rejected_when_the_tax_is_exclusive(self):
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_customer(paid_amount=7594.41, payment_exchange_rate="64.15", taxes=[_cwt(1000)]),
				_five_invoices(),
			)
		self.assertIn("less than the allocated total", str(caught.exception))
		self.assertIn("before the tax", str(caught.exception))

	def test_included_percentage_uses_the_settlement_and_not_a_backed_out_base(self):
		result = prepare_payment(
			_customer(
				taxes=[
					{
						"charge_type": "On Paid Amount",
						"account": "Output Tax",
						"add_deduct_tax": "Add",
						"included_in_paid_amount": 1,
						"rate": 12,
						"account_currency": "PHP",
						"cost_center": "Main",
					}
				]
			),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(result["paid_amount"], 112)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(_single(result, "Output Tax")["credit"], 672)
		self.assertEqual(result["accounts"][-1]["debit"], 6272)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertNotIn("tax_bank", [row.get("row_type") for row in result["accounts"]])
		self.assert_ledger(result)

	def test_included_percentage_withholding_reduces_the_bank_by_the_full_rate(self):
		result = prepare_payment(
			_customer(
				taxes=[
					{
						"charge_type": "On Net Total",
						"account": "Creditable Tax Withheld",
						"add_deduct_tax": "Deduct",
						"included_in_paid_amount": 1,
						"rate": 12,
						"account_currency": "PHP",
						"cost_center": "Main",
					}
				]
			),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(result["paid_amount"], 88)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["debit"], 672)
		self.assertEqual(result["accounts"][-1]["debit"], 4928)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_included_supplier_percentage_withholding_reduces_the_bank_credit(self):
		result = prepare_payment(
			_payment(
				taxes=[
					{
						"charge_type": "On Paid Amount",
						"account": "Withholding Tax Payable",
						"add_deduct_tax": "Deduct",
						"included_in_paid_amount": 1,
						"rate": 10,
						"account_currency": "PHP",
						"cost_center": "Main",
					}
				]
			),
			[_usd_on_php("PINV-USD", 100, booked=56, payment=56, doctype="Purchase Invoice", account="Creditors PHP")],
		)
		self.assertEqual(result["paid_amount"], 90)
		self.assertEqual(_single(result, "Withholding Tax Payable")["credit"], 560)
		self.assertEqual(result["accounts"][-1]["credit"], 5040)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_included_withholding_uses_the_net_amount_received(self):
		result = prepare_payment(
			_customer(payment_exchange_rate="64.15", taxes=[_cwt(1000, included=1)]),
			_five_invoices(),
		)
		self.assertEqual(result["paid_amount"], 7594.41)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(result["accounts"][-1]["debit"], 487181.4)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["debit"], 1000)
		self.assertEqual(result["exchange_gain_loss"], 39571.9)
		self.assertNotIn("tax_bank", [row.get("row_type") for row in result["accounts"]])
		self.assert_ledger(result)

	def test_supplier_withholding_reduces_the_bank_credit(self):
		result = prepare_payment(
			_payment(paid_amount=100, taxes=[_cwt(560, account="Withholding Tax Payable")]),
			[_usd_on_php("PINV-USD", 100, booked=56, payment=56, doctype="Purchase Invoice", account="Creditors PHP")],
		)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertEqual(_single(result, "Withholding Tax Payable")["credit"], 560)
		self.assertEqual(_net(result, "Bank USD")["credit"] - _net(result, "Bank USD")["debit"], Decimal("5040"))
		self.assertEqual(result["accounts"][0]["debit"], 5600)
		self.assert_ledger(result)

	def test_foreign_receipt_with_a_bank_charge_does_not_become_an_advance(self):
		result = prepare_payment(
			_customer(payment_exchange_rate=60, deductions=[_deduction("Bank Charges", 560)]),
			[_usd_on_php("SINV-USD", 100, booked=58, payment=60)],
		)
		self.assertEqual(result["paid_amount"], 90.67)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(_single(result, "Bank Charges")["debit"], 560)
		self.assertEqual(result["exchange_gain_loss"], 200.2)
		self.assertIsNone(result["advance"])
		self.assert_ledger(result)

	def test_foreign_payment_with_a_bank_charge_increases_the_bank_amount(self):
		result = prepare_payment(
			_payment(deductions=[_deduction("Bank Charges", 560)]),
			[_usd_on_php("PINV-USD", 100, booked=56, payment=56, doctype="Purchase Invoice", account="Creditors PHP")],
		)
		self.assertEqual(result["paid_amount"], 110)
		self.assertEqual(result["accounts"][-1]["credit"], 6160)
		self.assertEqual(_single(result, "Bank Charges")["debit"], 560)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_several_tax_rows_post_once_each(self):
		result = prepare_payment(
			_customer(
				paid_amount=100,
				taxes=[
					_cwt(100, account="Creditable Tax Withheld"),
					{
						"charge_type": "On Paid Amount",
						"account": "Documentary Stamp",
						"add_deduct_tax": "Add",
						"rate": 10,
						"account_currency": "PHP",
						"cost_center": "Main",
					},
				],
			),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["debit"], 100)
		self.assertEqual(_single(result, "Documentary Stamp")["credit"], 560)
		self.assertEqual(result["base_total_taxes_and_charges"], 460)
		self.assert_ledger(result)

	def test_previous_row_tax_uses_the_earlier_amount(self):
		rows = calculate_taxes(
			[
				{"charge_type": "Actual", "account": "First", "tax_amount": 1000, "cost_center": "Main"},
				{
					"charge_type": "On Previous Row Amount",
					"account": "Second",
					"rate": 10,
					"add_deduct_tax": "Deduct",
					"cost_center": "Main",
				},
			],
			Decimal("5000"),
			"PHP",
			"Main",
		)
		self.assertEqual([row["tax_amount"] for row in rows], [1000, 100])
		self.assertEqual(rows[1]["add_deduct"], "Deduct")

	def test_several_deductions_stay_manual(self):
		result = prepare_payment(
			_customer(
				paid_amount=100,
				deductions=[_deduction("Bank Charges", 10), _deduction("Write Off", -10)],
			),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(result["unallocated_amount"], 0)
		self.assertEqual(_single(result, "Bank Charges")["debit"], 10)
		self.assertEqual(_single(result, "Write Off")["credit"], 10)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_taxes_and_deductions_together(self):
		result = prepare_payment(
			_customer(paid_amount=100, taxes=[_cwt(100)], deductions=[_deduction("Bank Charges", 56)]),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(result["paid_amount"], 100)
		self.assertEqual(result["unallocated_amount"], 1)
		self.assertEqual(result["advance"]["amount"], 56)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["debit"], 100)
		self.assertEqual(_single(result, "Bank Charges")["debit"], 56)
		self.assert_ledger(result)

	def test_invoices_keep_their_own_booked_rates(self):
		result = prepare_payment(
			_customer(paid_amount=300, payment_exchange_rate=60, taxes=[_cwt(100)]),
			[
				_usd_on_php("SINV-A", 100, booked=50, payment=60),
				_usd_on_php("SINV-B", 200, booked=55, payment=60),
			],
		)
		self.assertEqual(_party_base(result), Decimal("16000"))
		self.assertEqual(result["exchange_gain_loss"], 2000)
		self.assertEqual(len({row["reference_name"] for row in result["accounts"] if row["reference_name"]}), 2)
		self.assert_ledger(result)

	def test_one_party_account_can_clear_several_invoices(self):
		result = prepare_payment(
			_customer(paid_amount=7610, payment_exchange_rate="64.15", taxes=[_cwt(100)]),
			_five_invoices(),
		)
		parties = [row for row in result["accounts"] if row["reference_name"]]
		self.assertEqual({row["account"] for row in parties}, {"Trade Receivables"})
		self.assertEqual(len(parties), 5)
		self.assert_ledger(result)

	def test_different_party_accounts_share_one_tax(self):
		result = prepare_payment(
			_customer(paid_amount=200, taxes=[_cwt(100)]),
			[
				_usd_on_php("SINV-A", 100, booked=56, payment=56, account="Debtors A"),
				_usd_on_php("SINV-B", 100, booked=56, payment=56, account="Debtors B"),
			],
		)
		self.assertEqual(
			sorted(row["account"] for row in result["accounts"] if row["reference_name"]),
			["Debtors A", "Debtors B"],
		)
		self.assertEqual(len([row for row in result["accounts"] if row["account"] == "Creditable Tax Withheld"]), 1)
		self.assert_ledger(result)

	def test_one_bank_clears_more_than_one_invoice_currency_with_a_tax(self):
		result = prepare_payment(
			_payment(
				paid_amount=892.86,
				taxes=[
					{
						"charge_type": "Actual",
						"account": "Withholding Tax Payable",
						"add_deduct_tax": "Deduct",
						"tax_amount": 100,
						"account_currency": "PHP",
						"cost_center": "Main",
					}
				],
			),
			[
				_invoice("PINV-USD", "USD", "Creditors USD", 500, booked_rate=55, payment_rate=56),
				_invoice("PINV-PHP", "PHP", "Creditors PHP", 10000, booked_rate=1, payment_rate=1),
				_invoice("PINV-EUR", "EUR", "Creditors EUR", 200, booked_rate=58, payment_rate=60),
			],
		)
		self.assertEqual(_single(result, "Withholding Tax Payable")["credit"], 100)
		self.assertEqual(result["exchange_gain_loss"], -900.16)
		self.assert_ledger(result)

	def test_partial_settlement_with_withholding_does_not_clear_the_open_balance(self):
		row = _usd_on_php("SINV-USD", 50, booked=58, payment=60)
		row["outstanding_amount"] = 100
		result = prepare_payment(_customer(paid_amount=50, taxes=[_cwt(100)]), [row])
		party = result["accounts"][0]
		self.assertEqual(party["credit_in_account_currency"], 2900)
		self.assertEqual(party["reference_name"], "SINV-USD")
		self.assertEqual(result["allocations"][0]["allocated_invoice_amount"], 50)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["reference_name"], "")
		self.assert_ledger(result)

	def test_extra_customer_cash_is_an_advance_and_not_an_exchange_gain(self):
		result = prepare_payment(
			_customer(
				paid_amount=110,
				taxes=[_cwt(100)],
				advance_account="Debtors PHP",
				advance_account_currency="PHP",
				advance_exchange_rate=1,
			),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(result["unallocated_amount"], 10)
		self.assertEqual(result["advance"]["base"], 560)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_extra_supplier_cash_is_an_advance(self):
		result = prepare_payment(
			_payment(
				paid_amount=120,
				advance_account="Creditors USD",
				advance_account_currency="USD",
				deductions=[_deduction("Bank Charges", 560)],
			),
			[_invoice("PINV-USD", "USD", "Creditors USD", 100, booked_rate=56, payment_rate=56)],
		)
		self.assertEqual(result["unallocated_amount"], 10)
		self.assertEqual(result["advance"]["amount"], 10)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assert_ledger(result)

	def test_exchange_loss_is_not_a_withholding_line(self):
		result = prepare_payment(
			_customer(paid_amount=100, payment_exchange_rate=60, taxes=[_cwt(100)]),
			[_usd_on_php("SINV-USD", 100, booked=70, payment=60)],
		)
		self.assertEqual(result["exchange_gain_loss"], -1000)
		gain = _single(result, "Exchange Gain/Loss")
		self.assertEqual(gain["debit"], 1000)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["debit"], 100)
		self.assert_ledger(result)

	def test_zero_exchange_difference_omits_the_exchange_line(self):
		result = prepare_payment(
			_customer(paid_amount=100, taxes=[_cwt(100)]),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(result["exchange_gain_loss"], 0)
		self.assertEqual(result["exchange_deduction_amount"], 0)
		self.assertNotIn("Exchange Gain/Loss", [row["account"] for row in result["accounts"]])
		self.assert_ledger(result)

	def test_bank_currency_rounding_stays_on_the_exchange_line(self):
		result = prepare_payment(
			_customer(payment_exchange_rate="64.15", taxes=[_cwt(1000, included=1)]),
			_five_invoices(),
		)
		self.assertEqual(result["exchange_gain_loss"], 39571.9)
		self.assert_ledger(result)

	def test_a_manual_exchange_deduction_is_kept_apart_from_the_calculated_one(self):
		result = prepare_payment(
			_customer(deductions=[_deduction("Exchange Gain/Loss", 56)]),
			[_usd_on_php("SINV-USD", 100, booked=50, payment=56)],
		)
		exchange_lines = [row for row in result["accounts"] if row["account"] == "Exchange Gain/Loss"]
		self.assertEqual(len(exchange_lines), 2)
		self.assertEqual(sorted(row["debit"] or row["credit"] for row in exchange_lines), [56, 600])
		self.assertEqual([row["is_exchange_gain_loss"] for row in result["deductions"]], [0])
		self.assert_ledger(result)

	def test_repeating_the_calculation_does_not_duplicate_the_exchange_row(self):
		first = prepare_payment(
			_customer(paid_amount=7610, payment_exchange_rate="64.15", taxes=[_cwt(1000)]),
			_five_invoices(),
		)
		second = prepare_payment(
			_customer(
				paid_amount=7610,
				payment_exchange_rate="64.15",
				taxes=[_cwt(1000)],
				deductions=[
					{
						"account": "Exchange Gain/Loss",
						"amount": first["exchange_deduction_amount"],
						"is_exchange_gain_loss": 1,
						"cost_center": "Main",
					}
				],
			),
			_five_invoices(),
		)
		self.assertEqual(second["exchange_gain_loss"], first["exchange_gain_loss"])
		self.assertEqual(second["accounts"], first["accounts"])
		self.assertEqual(second["deductions"], [])
		self.assertEqual(
			len([row for row in second["accounts"] if row["account"] == "Exchange Gain/Loss"]),
			1,
		)

	def test_the_same_input_previews_without_changing_the_result(self):
		payment = _customer(paid_amount=7610, payment_exchange_rate="64.15", taxes=[_cwt(1000)])
		rows = _five_invoices()
		self.assertEqual(prepare_payment(payment, rows), prepare_payment(payment, rows))

	def test_invalid_tax_currency_and_charge_type_are_rejected(self):
		with self.assertRaises(MultiCurrencyPaymentError) as currency:
			prepare_payment(
				_customer(paid_amount=100, taxes=[_cwt(10, currency="USD")]),
				[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
			)
		self.assertIn("must be PHP", str(currency.exception))
		with self.assertRaises(MultiCurrencyPaymentError) as charge:
			calculate_taxes(
				[{"charge_type": "On Net Total of Something", "account": "Tax", "tax_amount": 1}],
				Decimal("10"),
				"PHP",
				"Main",
			)
		self.assertIn("Charge type", str(charge.exception))
		with self.assertRaises(MultiCurrencyPaymentError) as short:
			prepare_payment(
				_customer(paid_amount=90),
				[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
			)
		self.assertIn("less than the allocated total", str(short.exception))

	def assert_ledger(self, result):
		debit, credit = _balanced(result["accounts"])
		self.assertEqual(debit, credit)
		self.assertEqual(result["difference_amount"], 0)
		bank_rows = [row for row in result["accounts"] if row.get("row_type") in ("bank", "tax_bank")]
		self.assertEqual(bank_rows[-1]["row_type"], "bank")

	def assert_no_tax_on_the_invoice(self, result):
		for row in result["accounts"]:
			if row.get("row_type") in ("tax", "tax_bank", "deduction") or row["account"] == "Exchange Gain/Loss":
				self.assertFalse(row["reference_name"])


def _customer(**overrides):
	payment = _payment(
		party_type="Customer",
		party="Northwind",
		bank_account="BDO USD",
		advance_account="Debtors PHP",
		advance_account_currency="PHP",
		advance_exchange_rate=1,
	)
	payment.update(overrides)
	return payment


def _php_invoice(name, amount, doctype="Sales Invoice", account="Debtors PHP"):
	return _invoice(name, "PHP", account, amount, booked_rate=1, payment_rate=1, doctype=doctype)


def _usd_on_php(name, amount, booked, payment, doctype="Sales Invoice", account="Debtors PHP"):
	row = _invoice(name, "USD", account, amount, booked_rate=booked, payment_rate=payment, doctype=doctype)
	row["account_currency"] = "PHP"
	row["allocated_invoice_amount"] = amount
	return row


def _five_invoices():
	return [
		_usd_on_php(name, amount, 58.95, 64.15, account="Trade Receivables")
		for name, amount in (
			("INV-MNL-00006712", 2010),
			("INN-MNL-00001532", 1577),
			("INV-MNL-00006881", 83),
			("INN-MNL-00001535", 3743),
			("INV-MNL-00006899", 197),
		)
	]


def _cwt(amount, account="Creditable Tax Withheld", included=0, currency="PHP"):
	return {
		"charge_type": "Actual",
		"account": account,
		"add_deduct_tax": "Deduct",
		"included_in_paid_amount": included,
		"tax_amount": amount,
		"account_currency": currency,
		"cost_center": "Main",
	}


def _deduction(account, amount):
	return {"account": account, "amount": amount, "cost_center": "Main", "account_currency": "PHP"}


def _party_base(result):
	return sum(
		(Decimal(str(row["credit"] or row["debit"])) for row in result["accounts"] if row["reference_name"]),
		Decimal(0),
	)


def _single(result, account):
	rows = [row for row in result["accounts"] if row["account"] == account]
	assert len(rows) == 1, rows
	return rows[0]


def _net(result, account):
	rows = [row for row in result["accounts"] if row["account"] == account]
	return {
		"debit": sum((Decimal(str(row["debit"])) for row in rows), Decimal(0)),
		"credit": sum((Decimal(str(row["credit"])) for row in rows), Decimal(0)),
		"debit_ccy": sum((Decimal(str(row["debit_in_account_currency"])) for row in rows), Decimal(0)),
		"credit_ccy": sum((Decimal(str(row["credit_in_account_currency"])) for row in rows), Decimal(0)),
	}


class TestTaxRowWiring(unittest.TestCase):
	def test_a_blank_actual_row_does_not_absorb_the_next_tax(self):
		desk = _desk()
		blank = _Child(idx=1, charge_type="Actual", account_head="", tax_amount=0, rate=0)
		real = _Child(
			idx=2,
			charge_type="Actual",
			account_head="Creditable Tax Withheld",
			add_deduct_tax="Deduct",
			tax_amount=1000,
			rate=0,
			cost_center="Main",
		)
		doc = _Doc(company="ASL", cost_center="Main", taxes=[blank, real], deductions=[])
		with _accounts(desk, {"Creditable Tax Withheld": "PHP"}):
			sources = desk._tax_sources(doc)
			self.assertEqual([row["account"] for row in sources], ["Creditable Tax Withheld"])
			result = prepare_payment(
				_customer(paid_amount=100, taxes=sources),
				[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
			)
			desk._write_tax_amounts(doc, result)
		self.assertFalse(blank.tax_amount)
		self.assertEqual(real.tax_amount, 1000)
		with _accounts(desk, {"Creditable Tax Withheld": "PHP"}):
			again = desk._tax_sources(doc)
		self.assertEqual(len(again), 1)
		self.assertEqual(again[0]["account"], "Creditable Tax Withheld")
		calculate_taxes(again, Decimal("5600"), "PHP", "Main")

	def test_tax_and_deduction_currency_comes_from_the_account(self):
		desk = _desk()
		tax = _Child(
			idx=1,
			charge_type="Actual",
			account_head="USD Tax",
			add_deduct_tax="Deduct",
			tax_amount=10,
			cost_center="Main",
		)
		deduction = _Child(account="USD Charges", amount=10, cost_center="Main")
		doc = _Doc(company="ASL", cost_center="Main", taxes=[tax], deductions=[deduction])
		with _accounts(desk, {"USD Tax": "USD", "USD Charges": "USD"}):
			taxes = desk._tax_sources(doc)
			deductions = desk._deduction_sources(doc)
		self.assertEqual(taxes[0]["account_currency"], "USD")
		self.assertEqual(deductions[0]["account_currency"], "USD")
		with self.assertRaises(MultiCurrencyPaymentError) as caught:
			prepare_payment(
				_customer(paid_amount=100, taxes=taxes, deductions=deductions),
				[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
			)
		self.assertIn("must be PHP", str(caught.exception))

	def test_a_company_currency_account_is_used_when_the_row_has_no_currency(self):
		desk = _desk()
		tax = _Child(
			idx=1,
			charge_type="Actual",
			account_head="Creditable Tax Withheld",
			add_deduct_tax="Deduct",
			tax_amount=100,
			cost_center="Main",
		)
		doc = _Doc(company="ASL", cost_center="Main", taxes=[tax], deductions=[])
		self.assertIsNone(tax.get("account_currency"))
		with _accounts(desk, {"Creditable Tax Withheld": "PHP"}):
			sources = desk._tax_sources(doc)
		self.assertEqual(sources[0]["account_currency"], "PHP")
		result = prepare_payment(
			_customer(paid_amount=100, taxes=sources),
			[_usd_on_php("SINV-USD", 100, booked=56, payment=56)],
		)
		self.assertEqual(_single(result, "Creditable Tax Withheld")["debit"], 100)
		self.assert_ledger(result)

	def assert_ledger(self, result):
		debit, credit = _balanced(result["accounts"])
		self.assertEqual(debit, credit)


class _Child(dict):
	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError as exc:
			raise AttributeError(name) from exc

	def __setattr__(self, name, value):
		self[name] = value


class _Doc:
	def __init__(self, **values):
		self.__dict__.update(values)

	def get(self, name, default=None):
		return getattr(self, name, default)


class _accounts:
	def __init__(self, desk, currencies):
		self.desk = desk
		self.currencies = currencies
		self.previous = None

	def __enter__(self):
		self.previous = self.desk.ledger

		def ledger(name, company):
			currency = self.currencies[name]
			return type("Account", (), {"name": name, "company": company, "account_currency": currency})()

		self.desk.ledger = ledger
		return ledger

	def __exit__(self, exc_type, exc, traceback):
		self.desk.ledger = self.previous


def _desk():
	import sys
	import types

	if "frappe" not in sys.modules:
		frappe = types.ModuleType("frappe")

		def whitelist(*_args, **_kwargs):
			def decorator(fn):
				return fn

			return decorator

		frappe.whitelist = whitelist
		frappe._ = lambda message, *_args, **_kwargs: message
		frappe.throw = lambda *args, **_kwargs: (_ for _ in ()).throw(RuntimeError(args[0] if args else ""))
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		sys.modules["frappe"] = frappe
	from frappehero.finance_desk import multi_currency_payment as desk

	return desk


if __name__ == "__main__":
	unittest.main()
