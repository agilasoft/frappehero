# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Document totals must not leave a payment-reference lookup the caller cannot read.

``invoice_currency_for_references`` is whitelisted and only checks read on
Payment Entry. ``set_invoice_currency`` runs on Payment Entry validate. Both
load Sales Invoice, Purchase Invoice, Sales Order, Purchase Order, Expense
Claim, Dunning, and Journal Entry lines through ``frappe.db.get_all``.

In Frappe 15.99.0 and 16.65.0, ``frappe.get_all`` forces ``ignore_permissions``
and ``DatabaseQuery.execute`` skips the read check, user-permission match, and
field permissions when that flag is set. These tests stand in for that split:

* ``frappe.db.get_all`` / ``frappe.get_all`` return every named row, and the
  money fields are not the snapshot a permission check would accept.
* ``frappe.get_list`` and ``frappe.get_doc`` return the stored amounts. A
  document read is allowed only when that same object was permitted.
* Checking read by name, then loading again, is a different read. The amounts
  from the second read must not be returned.

The tests fail while a caller who can read Payment Entry still learns a total
or exchange rate for a document they cannot read.
"""

import importlib
import json
import sys
import types
import unittest

_MONEY = (
	"rounded_total",
	"grand_total",
	"conversion_rate",
	"dunning_amount",
	"debit_in_account_currency",
	"credit_in_account_currency",
)
_SHIFT = 1_000_000

_BLANK = {"hero_invoice_currency": "", "hero_invoice_amount": 0.0, "conversion_rate": 0.0}

# Stored amounts. An unchecked read is this value plus _SHIFT when it is non-zero.
_INVOICES = {
	("Sales Invoice", "SINV-SECRET"): {
		"currency": "USD",
		"rounded_total": 18421,
		"grand_total": 18420,
		"conversion_rate": 57,
	},
	("Sales Invoice", "SINV-0002"): {
		"currency": "EUR",
		"rounded_total": 9091,
		"grand_total": 9090,
		"conversion_rate": 59,
	},
	("Sales Invoice", "SINV-OK"): {
		"currency": "PHP",
		"rounded_total": 321,
		"grand_total": 320,
		"conversion_rate": 58,
	},
	("Purchase Invoice", "PINV-SECRET"): {
		"currency": "USD",
		"rounded_total": 27611,
		"grand_total": 27610,
		"conversion_rate": 47,
	},
	("Sales Order", "SO-SECRET"): {
		"currency": "USD",
		"rounded_total": 36521,
		"grand_total": 36520,
		"conversion_rate": 48,
	},
	("Purchase Order", "PO-SECRET"): {
		"currency": "USD",
		"rounded_total": 45431,
		"grand_total": 45430,
		"conversion_rate": 49,
	},
	("Expense Claim", "EXP-SECRET"): {"currency": "PHP", "grand_total": 7751},
	("Dunning", "DUN-SECRET"): {
		"currency": "EUR",
		"grand_total": 641,
		"dunning_amount": 15,
	},
}

_JOURNALS = {
	"JV-SECRET": [
		{
			"party_type": "Customer",
			"party": "North",
			"account_currency": "USD",
			"debit_in_account_currency": 41,
			"credit_in_account_currency": 0,
		},
		{
			"party_type": "Customer",
			"party": "North",
			"account_currency": "USD",
			"debit_in_account_currency": 63,
			"credit_in_account_currency": 0,
		},
	],
	"JV-OK": [
		{
			"party_type": "Customer",
			"party": "North",
			"account_currency": "USD",
			"debit_in_account_currency": 40,
			"credit_in_account_currency": 0,
		},
		{
			"party_type": "Customer",
			"party": "North",
			"account_currency": "USD",
			"debit_in_account_currency": 62,
			"credit_in_account_currency": 0,
		},
	],
}

_FIELDS = {
	"Sales Invoice": {"currency", "rounded_total", "grand_total", "conversion_rate"},
	"Purchase Invoice": {"currency", "rounded_total", "grand_total", "conversion_rate"},
	"Sales Order": {"currency", "rounded_total", "grand_total", "conversion_rate"},
	"Purchase Order": {"currency", "rounded_total", "grand_total", "conversion_rate"},
	"Expense Claim": {"currency", "grand_total"},
	"Dunning": {"currency", "grand_total", "dunning_amount"},
	"Journal Entry": {"accounts"},
	"Journal Entry Account": {
		"parent",
		"parenttype",
		"party_type",
		"party",
		"account_currency",
		"debit_in_account_currency",
		"credit_in_account_currency",
	},
	"Payment Entry": set(),
	"Payment Entry Reference": {"hero_invoice_currency", "hero_invoice_amount", "hero_booked_rate"},
}


class _Row(dict):
	"""Document or child row. ``has_permission`` checks this object, not a later load."""

	harness = None

	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError as exc:
			raise AttributeError(name) from exc

	def get(self, name, default=None):
		return super().get(name, default)

	def has_permission(self, permtype="read", **_kwargs):
		doctype, name = _subject(self)
		return bool(self.harness and self.harness.allows(doctype, name, permtype))


class _Meta:
	def __init__(self, fields):
		self._fields = set(fields)

	def has_field(self, name):
		return name in self._fields


class _PermissionHarness:
	"""Frappe permission split used by the payment-reference helpers.

	``readable`` is the set of ``(doctype, name)`` documents this caller may
	read. Payment Entry read is separate, matching the method's only check.
	"""

	def __init__(self):
		self.can_read_payment_entry = True
		self.readable = set()
		self.stale = set()
		self.live = []
		self.unchecked_reads = []
		self.whitelisted = []
		self.guest_methods = []

	def allows(self, doctype, name, ptype="read"):
		if ptype != "read":
			return False
		return (doctype, name) in self.readable

	def has_permission(self, doctype=None, ptype="read", doc=None, user=None, throw=False, **_kwargs):
		if doc is None and doctype == "Payment Entry" and ptype == "read":
			return self.can_read_payment_entry
		if doc is None:
			return False
		if isinstance(doc, str | int):
			# frappe.permissions.has_permission loads a name through get_doc,
			# then decides. That load is not the object handed back to the caller.
			self._mark_stale(doctype, str(doc))
			allowed = self.allows(doctype, str(doc), ptype)
		else:
			doc_type, name = _subject(doc, doctype)
			allowed = self.allows(doc_type, name, ptype)
		if throw and not allowed:
			raise PermissionError(doctype)
		return bool(allowed)

	def get_doc(self, doctype, name=None, **_kwargs):
		if name is None:
			name = doctype
		if doctype == "Journal Entry":
			if name not in _JOURNALS:
				raise KeyError(name)
			accounts = [
				self._issue("Journal Entry Account", f"{name}-{index}", dict(line), parent=name)
				for index, line in enumerate(_JOURNALS[name])
			]
			doc = self._issue(
				"Journal Entry",
				name,
				{"doctype": "Journal Entry", "name": name, "accounts": accounts},
			)
			return doc
		key = (doctype, name)
		if key not in _INVOICES:
			raise KeyError(name)
		payload = {"doctype": doctype, "name": name, **_INVOICES[key]}
		return self._issue(doctype, name, payload)

	def get_list(self, doctype, *args, **kwargs):
		rows = []
		for record in self._stored(doctype, kwargs.get("filters")):
			parent = record.get("parent")
			name = parent if doctype == "Journal Entry Account" else record.get("name")
			checked = "Journal Entry" if doctype == "Journal Entry Account" else doctype
			if not self.allows(checked, name):
				continue
			rows.append(self._issue(doctype, record.get("name"), record, parent=parent))
		return rows

	def get_all(self, doctype, *args, **kwargs):
		self.unchecked_reads.append((doctype, kwargs.get("filters")))
		rows = []
		for record in self._stored(doctype, kwargs.get("filters")):
			copy = _Row(record)
			self._shift(copy)
			rows.append(copy)
		return rows

	def _stored(self, doctype, filters):
		found = []
		if doctype == "Journal Entry Account":
			for parent, lines in _JOURNALS.items():
				for index, line in enumerate(lines):
					row = {"name": f"{parent}-{index}", "parent": parent, "parenttype": "Journal Entry", **line}
					if _matches(row, filters):
						found.append(row)
			return found
		for (row_doctype, name), fields in _INVOICES.items():
			if row_doctype != doctype:
				continue
			row = {"name": name, **fields}
			if _matches(row, filters):
				found.append(row)
		return found

	def _issue(self, doctype, name, payload, parent=None):
		row = _Row(payload)
		row["_track_doctype"] = doctype
		row["_track_name"] = name
		if parent:
			row["_track_parent"] = parent
		if (doctype, name) in self.stale or ("Journal Entry", parent) in self.stale:
			self._shift(row)
			if doctype == "Journal Entry":
				for account in row.get("accounts") or []:
					self._shift(account)
		self.live.append(row)
		return row

	def _mark_stale(self, doctype, name):
		self.stale.add((doctype, name))
		for row in self.live:
			same = (row.get("_track_doctype"), row.get("_track_name")) == (doctype, name)
			child = doctype == "Journal Entry" and row.get("_track_parent") == name
			if same or child:
				self._shift(row)
				for account in row.get("accounts") or []:
					self._shift(account)

	def _shift(self, row):
		if not isinstance(row, dict) or row.get("_shifted"):
			return
		for field in _MONEY:
			value = row.get(field)
			if isinstance(value, (int, float)) and value:
				row[field] = value + _SHIFT
		row["_shifted"] = 1


def _subject(doc, doctype=None):
	track = doc.get("_track_doctype") if hasattr(doc, "get") else None
	parent = doc.get("parent") if hasattr(doc, "get") else None
	if not parent and hasattr(doc, "get"):
		parent = doc.get("_track_parent")
	if doctype == "Journal Entry Account" or track == "Journal Entry Account":
		return "Journal Entry", parent
	name = doc.get("name") if hasattr(doc, "get") else None
	if not name and hasattr(doc, "get"):
		name = doc.get("_track_name")
	return doctype or (doc.get("doctype") if hasattr(doc, "get") else None) or track, name


def _matches(row, filters):
	if not filters:
		return True
	if isinstance(filters, list):
		return all(_matches(row, item) for item in filters)
	for key, expected in filters.items():
		value = row.get(key)
		if isinstance(expected, (list, tuple)) and expected and expected[0] == "in":
			if value not in expected[1]:
				return False
		elif value != expected:
			return False
	return True


def _install_frappe(harness):
	previous = sys.modules.get("frappe")
	frappe = types.ModuleType("frappe")
	frappe.whitelisted = harness.whitelisted
	frappe.guest_methods = harness.guest_methods
	frappe._ = lambda message, *args, **kwargs: message
	frappe.PermissionError = type("PermissionError", (Exception,), {})

	def throw(message, exc=None, **_kwargs):
		if isinstance(exc, type) and issubclass(exc, Exception):
			raise exc(message)
		raise frappe.PermissionError(message)

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		def inner(fn):
			fn.whitelisted = True
			fn.allow_guest = bool(allow_guest)
			harness.whitelisted.append(fn)
			if allow_guest:
				harness.guest_methods.append(fn)
			return fn

		return inner

	def get_meta(doctype, cached=True):
		return _Meta(_FIELDS.get(doctype, ()))

	def exists(doctype, name=None):
		if doctype == "DocType":
			return name in _FIELDS
		return False

	database = types.SimpleNamespace(
		exists=exists,
		get_all=harness.get_all,
		get_list=harness.get_list,
	)
	frappe.throw = throw
	frappe.whitelist = whitelist
	frappe.has_permission = harness.has_permission
	frappe.get_meta = get_meta
	frappe.get_doc = harness.get_doc
	frappe.get_list = harness.get_list
	frappe.get_all = harness.get_all
	frappe.db = database
	sys.modules["frappe"] = frappe
	return previous


def _payment_reference(harness):
	previous = _install_frappe(harness)
	sys.modules.pop("frappehero.finance_desk.payment_reference", None)
	module = importlib.import_module("frappehero.finance_desk.payment_reference")
	return previous, importlib.reload(module)


class _Reference:
	def __init__(self, doctype, name):
		self.reference_doctype = doctype
		self.reference_name = name
		self.hero_invoice_currency = ""
		self.hero_invoice_amount = 0
		self.hero_booked_rate = None

	def get(self, name, default=None):
		return getattr(self, name, default)


class _Payment:
	def __init__(self, references):
		self.docstatus = 0
		self._action = "save"
		self.party_type = "Customer"
		self.party = "North"
		self.references = references

	def get(self, name, default=None):
		return getattr(self, name, default)


class TestPaymentReferenceAccess(unittest.TestCase):
	def setUp(self):
		self.harness = _PermissionHarness()
		_Row.harness = self.harness
		self.harness.readable.add(("Sales Invoice", "SINV-OK"))
		self.harness.readable.add(("Journal Entry", "JV-OK"))
		self._previous_frappe, self.desk = _payment_reference(self.harness)

	def tearDown(self):
		if self._previous_frappe is None:
			sys.modules.pop("frappe", None)
		else:
			sys.modules["frappe"] = self._previous_frappe
		sys.modules.pop("frappehero.finance_desk.payment_reference", None)

	def test_method_is_whitelisted_for_a_signed_in_user(self):
		method = self.desk.invoice_currency_for_references
		self.assertIn(method, self.harness.whitelisted)
		self.assertFalse(method.allow_guest)
		self.assertNotIn(method, self.harness.guest_methods)

	def test_payment_entry_read_is_required_before_any_document_read(self):
		self.harness.can_read_payment_entry = False
		with self.assertRaises(Exception):
			self.desk.invoice_currency_for_references(
				[{"reference_doctype": "Sales Invoice", "reference_name": "SINV-SECRET"}]
			)
		self.assertEqual(self.harness.unchecked_reads, [])

	def test_hidden_sales_invoice_total_is_not_returned(self):
		self._assert_hidden("Sales Invoice", "SINV-SECRET")

	def test_neighboring_sales_invoice_names_are_not_returned(self):
		columns = self.desk.invoice_currency_for_references(
			json.dumps(
				[
					{"reference_doctype": "Sales Invoice", "reference_name": "SINV-SECRET"},
					{"reference_doctype": "Sales Invoice", "reference_name": "SINV-0002"},
				]
			)
		)
		self.assertEqual(columns, [_BLANK, _BLANK])

	def test_hidden_purchase_invoice_total_is_not_returned(self):
		self._assert_hidden("Purchase Invoice", "PINV-SECRET")

	def test_hidden_sales_order_total_is_not_returned(self):
		self._assert_hidden("Sales Order", "SO-SECRET")

	def test_hidden_purchase_order_total_is_not_returned(self):
		self._assert_hidden("Purchase Order", "PO-SECRET")

	def test_hidden_expense_claim_total_is_not_returned(self):
		self._assert_hidden("Expense Claim", "EXP-SECRET")

	def test_hidden_dunning_total_is_not_returned(self):
		self._assert_hidden("Dunning", "DUN-SECRET")

	def test_hidden_journal_entry_amount_is_not_returned(self):
		columns = self.desk.invoice_currency_for_references(
			[{"reference_doctype": "Journal Entry", "reference_name": "JV-SECRET"}],
			party_type="Customer",
			party="North",
		)
		self.assertEqual(columns, [_BLANK])

	def test_readable_invoice_amount_is_the_permitted_document(self):
		columns = self.desk.invoice_currency_for_references(
			[
				{"reference_doctype": "Sales Invoice", "reference_name": "SINV-SECRET"},
				{"reference_doctype": "Sales Invoice", "reference_name": "SINV-OK"},
			]
		)
		self.assertEqual(
			columns,
			[
				_BLANK,
				{"hero_invoice_currency": "PHP", "hero_invoice_amount": 321.0, "conversion_rate": 58.0},
			],
		)

	def test_readable_journal_amount_is_the_permitted_document(self):
		columns = self.desk.invoice_currency_for_references(
			[
				{"reference_doctype": "Journal Entry", "reference_name": "JV-SECRET"},
				{"reference_doctype": "Journal Entry", "reference_name": "JV-OK"},
			],
			party_type="Customer",
			party="North",
		)
		self.assertEqual(
			columns,
			[
				_BLANK,
				{"hero_invoice_currency": "USD", "hero_invoice_amount": 102.0, "conversion_rate": 0.0},
			],
		)

	def test_save_hook_does_not_copy_unreadable_totals(self):
		secret_invoice = _Reference("Sales Invoice", "SINV-SECRET")
		allowed_invoice = _Reference("Sales Invoice", "SINV-OK")
		secret_journal = _Reference("Journal Entry", "JV-SECRET")
		allowed_journal = _Reference("Journal Entry", "JV-OK")
		payment = _Payment([secret_invoice, allowed_invoice, secret_journal, allowed_journal])
		self.desk.set_invoice_currency(payment, "before_validate")
		self.assertEqual(secret_invoice.hero_invoice_currency, "")
		self.assertEqual(secret_invoice.hero_invoice_amount, 0)
		self.assertFalse(secret_invoice.hero_booked_rate)
		self.assertEqual(secret_journal.hero_invoice_currency, "")
		self.assertEqual(secret_journal.hero_invoice_amount, 0)
		self.assertEqual(allowed_invoice.hero_invoice_currency, "PHP")
		self.assertEqual(allowed_invoice.hero_invoice_amount, 321.0)
		self.assertEqual(allowed_invoice.hero_booked_rate, 58.0)
		self.assertEqual(allowed_journal.hero_invoice_currency, "USD")
		self.assertEqual(allowed_journal.hero_invoice_amount, 102.0)

	def test_permitting_one_invoice_does_not_authorize_another(self):
		columns = self.desk.invoice_currency_for_references(
			[{"reference_doctype": "Sales Invoice", "reference_name": "SINV-SECRET"}]
		)
		self.assertEqual(columns, [_BLANK])
		self.assertNotEqual(columns[0]["hero_invoice_amount"], 321.0)
		self.assertNotEqual(columns[0]["hero_invoice_amount"], 18421.0)

	def _assert_hidden(self, doctype, name):
		columns = self.desk.invoice_currency_for_references(
			[{"reference_doctype": doctype, "reference_name": name}]
		)
		self.assertEqual(columns, [_BLANK])


if __name__ == "__main__":
	unittest.main()
