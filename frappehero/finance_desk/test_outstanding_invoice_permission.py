# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Invoice reads behind Payment Entry permission must follow the caller's own permissions.

These tests fail while the vulnerability is present. A caller who may read
Payment Entry, but who is missing Sales Invoice or Purchase Invoice read, or
whose user permissions hide a customer, supplier, company, or invoice, must
not receive that invoice's name, currency, outstanding amount, or ledger
account.

The permission double follows Frappe 15.99.0 and 16.0.0, the versions this app
declares (``pyproject.toml``: frappe >=15,<18):

- ``frappe.get_all`` forces ``ignore_permissions=True`` and then calls
  ``get_list`` (``frappe/__init__.py`` get_all). ``frappe.db.get_all`` is that
  function (``frappe/database/database.py``).
- ``DatabaseQuery.execute`` checks read permission and user-permission match
  conditions only when ``ignore_permissions`` is false
  (``frappe/model/db_query.py`` execute, build_conditions, add_user_permissions).
- ``frappe.db.get_value`` reads the row without a permission check
  (``frappe/database/database.py`` get_value).
- ``Document.__init__`` from a dict does not check permissions
  (``frappe/model/document.py``). ``preview`` builds the payment that way.
- Whitelisted methods are callable by any logged-in user
  (``frappe/handler.py`` execute_cmd, ``frappe/__init__.py`` is_whitelisted).
  ``@frappe.whitelist()`` does not set ``allow_guest``.
"""

import importlib
import sys
import types
import unittest

SECRET_NAME = "SINV-SECRET-9f3"
SECRET_AMOUNT = "86421.37"
SECRET_ACCOUNT = "Receivable-Secret-9f3"
SECRET_CURRENCY = "XAU"
SUPPLIER_SECRET_NAME = "PINV-SECRET-9f3"
SUPPLIER_SECRET_AMOUNT = "97531.42"
SUPPLIER_SECRET_ACCOUNT = "Payable-Secret-9f3"
JOURNAL_SECRET_AMOUNT = "13579.24"
DUNNING_SECRET_AMOUNT = "24680.13"
ALLOWED_NAME = "SINV-ALLOWED"
ALLOWED_AMOUNT = 10
ALLOWED_ACCOUNT = "Receivable-Visible"
POSTING = "2024-02-17"


def _install_frappe():
	frappe = types.ModuleType("frappe")
	store = _Store()

	class PermissionError(Exception):
		pass

	class ValidationError(Exception):
		pass

	class Row(dict):
		def __getattr__(self, name):
			try:
				return self[name]
			except KeyError as exc:
				raise AttributeError(name) from exc

		def __setattr__(self, name, value):
			self[name] = value

	class Flags(dict):
		def __getattr__(self, name):
			try:
				return self[name]
			except KeyError as exc:
				raise AttributeError(name) from exc

		def __setattr__(self, name, value):
			self[name] = value

	class Doc:
		"""A payment built from the caller's dict. No permission check, matching Document.__init__."""

		def __init__(self, data):
			self.flags = Flags()
			for key, value in data.items():
				if key == "references":
					value = [Row(dict(row)) for row in value or []]
				elif key in ("taxes", "deductions") and isinstance(value, list):
					value = [Row(dict(row)) for row in value]
				setattr(self, key, value)
			if not hasattr(self, "references"):
				self.references = []
			if not hasattr(self, "taxes"):
				self.taxes = []
			if not hasattr(self, "deductions"):
				self.deductions = []

		def get(self, name, default=None):
			return getattr(self, name, default)

	class Meta:
		def __init__(self, doctype):
			self.name = doctype
			self.permissions = []

		def has_field(self, fieldname):
			return fieldname in _FIELDS.get(self.name, set())

		def get_link_fields(self):
			return [
				types.SimpleNamespace(fieldname=fieldname, options=option, ignore_user_permissions=False)
				for fieldname, option in _LINK_FIELDS.get(self.name, ())
			]

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		def inner(fn):
			fn._frappe_whitelisted = True
			fn._frappe_allow_guest = bool(allow_guest)
			return fn

		return inner

	def throw(msg, exc=None, **_kwargs):
		if exc is None:
			exc = ValidationError
		if isinstance(exc, BaseException):
			raise exc
		raise exc(msg)

	def get_meta(doctype):
		return Meta(doctype)

	def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **_kwargs):
		"""Role permission, plus user permissions when a document is named.

		Matches ``frappe.has_permission``: a doctype check does not apply user
		permissions; a document check does, including link fields
		(``frappe/permissions.py`` has_permission, has_user_permission).
		"""
		principal = store.users[user or store.user]
		if doc is not None and not isinstance(doc, str):
			doc = getattr(doc, "name", None)
		if ptype != "read":
			allowed = False
		elif doc is None:
			allowed = doctype in principal["read"]
		else:
			row = store.docs.get((doctype, doc))
			allowed = bool(row) and doctype in principal["read"] and _row_visible(principal, doctype, row)
		if throw and not allowed:
			label = f"{doctype} {doc}" if doc else str(doctype)
			raise PermissionError(f"No permission for {label}")
		return allowed

	def get_list(doctype, *args, **kwargs):
		"""Permission-aware list. ``ignore_permissions`` skips the checks, as DatabaseQuery does."""
		filters = _filters_from(args, kwargs)
		ignore = bool(kwargs.get("ignore_permissions"))
		principal = store.users[store.user]
		if not ignore and doctype not in principal["read"]:
			raise PermissionError(f"No permission for {doctype}")
		rows = []
		for (stored_doctype, _name), row in store.docs.items():
			if stored_doctype != doctype:
				continue
			if not _matches(row, filters):
				continue
			if not ignore and not _row_visible(principal, doctype, row):
				continue
			rows.append(row)
		rows.sort(key=lambda row: (str(row.get("posting_date") or ""), str(row.get("name") or "")))
		return rows

	def get_all(doctype, *args, **kwargs):
		# frappe/__init__.py get_all: the flag is forced on, so a caller who
		# passes ignore_permissions=False still skips permissions.
		kwargs = dict(kwargs)
		kwargs["ignore_permissions"] = True
		if "limit_page_length" not in kwargs:
			kwargs["limit_page_length"] = 0
		return get_list(doctype, *args, **kwargs)

	def get_value(doctype, filters, fieldname, as_dict=False, **_kwargs):
		"""Direct read. No permission check, matching Database.get_value."""
		found = _find(doctype, filters)
		if not found:
			return None
		if fieldname == "*":
			return Row(dict(found))
		if isinstance(fieldname, str):
			return found.get(fieldname)
		return Row({name: found.get(name) for name in fieldname})

	def exists(doctype, name=None):
		if name is None:
			return doctype in _DOCTYPES
		if doctype == "DocType":
			return name in _DOCTYPES
		return (doctype, name) in store.docs

	def get_doc(arg, name=None, **_kwargs):
		if isinstance(arg, str):
			row = store.docs.get((arg, name))
			if not row:
				throw(f"{arg} {name} not found")
			return Doc(dict(row))
		if isinstance(arg, dict):
			doc = Doc(arg)
			store.built.append(doc)
			return doc
		raise ValueError("get_doc expects a dict or a doctype name")

	database = types.SimpleNamespace(
		get_all=get_all,
		get_list=get_list,
		get_value=get_value,
		exists=exists,
	)
	frappe.whitelist = whitelist
	frappe.throw = throw
	frappe._ = lambda message, *_args, **_kwargs: message
	frappe.PermissionError = PermissionError
	frappe.ValidationError = ValidationError
	frappe.get_meta = get_meta
	frappe.has_permission = has_permission
	frappe.get_list = get_list
	frappe.get_all = get_all
	frappe.get_doc = get_doc
	frappe.get_value = get_value
	frappe.db = database
	frappe.session = types.SimpleNamespace(user=None)
	frappe._store = store
	frappe._Row = Row
	sys.modules["frappe"] = frappe
	return frappe


class _Store:
	def __init__(self):
		self.docs = {}
		self.users = {}
		self.user = None
		self.built = []

	def add(self, doctype, **fields):
		fields["doctype"] = doctype
		row = sys.modules["frappe"]._Row(fields)
		self.docs[(doctype, fields["name"])] = row
		return row

	def login(self, name):
		self.user = name
		sys.modules["frappe"].session.user = name
		self.built = []


# Link fields that do not set ignore_user_permissions on ERPNext v15.99.0
# Sales Invoice and Purchase Invoice (customer, supplier, company, accounts, currency).
_LINK_FIELDS = {
	"Sales Invoice": (
		("customer", "Customer"),
		("company", "Company"),
		("debit_to", "Account"),
		("currency", "Currency"),
	),
	"Purchase Invoice": (
		("supplier", "Supplier"),
		("company", "Company"),
		("credit_to", "Account"),
		("currency", "Currency"),
	),
	"Sales Order": (("customer", "Customer"), ("company", "Company"), ("currency", "Currency")),
	"Purchase Order": (("supplier", "Supplier"), ("company", "Company"), ("currency", "Currency")),
	"Expense Claim": (("employee", "Employee"), ("company", "Company")),
	"Journal Entry": (("company", "Company"),),
	"Journal Entry Account": (
		("party", "Customer"),
		("account", "Account"),
		("account_currency", "Currency"),
	),
	"Dunning": (("customer", "Customer"), ("company", "Company"), ("currency", "Currency")),
	"Customer": (),
	"Supplier": (),
	"Company": (),
	"Account": (("company", "Company"), ("account_currency", "Currency")),
}

_FIELDS = {
	"Company": {"default_currency", "exchange_gain_loss_account", "cost_center"},
	"Account": {"name", "company", "account_currency", "is_group", "account_type", "disabled"},
	"Payment Entry": {"hero_multi_account"},
	"Payment Entry Reference": {"hero_account", "hero_allocated_invoice_amount", "hero_booked_rate"},
	"Sales Invoice": {
		"name",
		"currency",
		"rounded_total",
		"grand_total",
		"conversion_rate",
		"company",
		"customer",
		"outstanding_amount",
		"debit_to",
		"posting_date",
		"docstatus",
	},
	"Purchase Invoice": {
		"name",
		"currency",
		"rounded_total",
		"grand_total",
		"conversion_rate",
		"company",
		"supplier",
		"outstanding_amount",
		"credit_to",
		"posting_date",
		"docstatus",
	},
	"Sales Order": {"name", "currency", "rounded_total", "grand_total", "conversion_rate"},
	"Purchase Order": {"name", "currency", "rounded_total", "grand_total", "conversion_rate"},
	"Expense Claim": {"name", "currency", "grand_total", "conversion_rate"},
	"Dunning": {"name", "currency", "grand_total", "dunning_amount"},
	"Journal Entry": {"name", "company"},
	"Journal Entry Account": {
		"parent",
		"parenttype",
		"party_type",
		"party",
		"account_currency",
		"debit_in_account_currency",
		"credit_in_account_currency",
	},
	"Currency Exchange": {"exchange_rate", "from_currency", "to_currency", "date"},
}

_DOCTYPES = set(_FIELDS) | {"DocType", "Customer", "Supplier"}


def _filters_from(args, kwargs):
	filters = kwargs.get("filters")
	if filters is None and args:
		filters = args[0]
	return filters or {}


def _matches(row, filters):
	if isinstance(filters, str):
		return row.get("name") == filters
	for field, expected in filters.items():
		value = row.get(field)
		if isinstance(expected, (list, tuple)):
			operator = expected[0]
			operand = expected[1]
			if operator == ">":
				if not (value is not None and value > operand):
					return False
			elif operator == "in":
				if value not in operand:
					return False
			elif operator == "!=":
				if value == operand:
					return False
			else:
				raise AssertionError(f"unsupported filter {operator}")
		elif value != expected:
			return False
	return True


def _find(doctype, filters):
	if isinstance(filters, str):
		return sys.modules["frappe"]._store.docs.get((doctype, filters))
	for (stored_doctype, _name), row in sys.modules["frappe"]._store.docs.items():
		if stored_doctype == doctype and _matches(row, filters):
			return row
	return None


def _allowed_docs(rules, for_doctype):
	names = []
	for rule in rules:
		applicable = rule.get("applicable_for") or ""
		if not applicable or applicable == for_doctype:
			names.append(rule["doc"])
	return names


def _row_visible(principal, doctype, row):
	"""User permissions on the document name and on link fields. No rules means no extra limit."""
	rules = principal["user_permissions"]
	if not rules:
		return True
	if doctype in rules:
		allowed = _allowed_docs(rules[doctype], doctype)
		if allowed and str(row.get("name")) not in allowed:
			return False
	for fieldname, option in _LINK_FIELDS.get(doctype, ()):
		if option not in rules:
			continue
		allowed = _allowed_docs(rules[option], doctype)
		value = row.get(fieldname)
		if not value or not allowed:
			continue
		if str(value) not in allowed:
			return False
	return True


def _call(method, user, **kwargs):
	"""Desk call: logged-in users may invoke a whitelist; guests may not."""
	if not getattr(method, "_frappe_whitelisted", False):
		raise sys.modules["frappe"].PermissionError("Method not allowed")
	if user == "Guest" and not getattr(method, "_frappe_allow_guest", False):
		raise sys.modules["frappe"].PermissionError("Login to access")
	sys.modules["frappe"]._store.login(user)
	return method(**kwargs)


def _texts(*values):
	chunks = [repr(value) for value in values]
	chunks.extend(repr(doc.__dict__) for doc in sys.modules["frappe"]._store.built)
	return "\n".join(chunks)


_frappe = _install_frappe()
desk = importlib.import_module("frappehero.finance_desk.multi_currency_payment")
references = importlib.import_module("frappehero.finance_desk.payment_reference")
desk = importlib.reload(desk)
references = importlib.reload(references)


def _user(name, read, user_permissions=None):
	sys.modules["frappe"]._store.users[name] = {
		"read": set(read),
		"user_permissions": user_permissions or {},
	}


def _ledger():
	store = sys.modules["frappe"]._store
	store.add(
		"Company",
		name="ASL",
		default_currency="PHP",
		exchange_gain_loss_account="Exchange Gain/Loss",
		cost_center="Main",
	)
	store.add(
		"Company",
		name="OTHER",
		default_currency="PHP",
		exchange_gain_loss_account="Exchange Gain/Loss",
		cost_center="Main",
	)
	for company, bank in (("ASL", "Bank-PHP"), ("OTHER", "Bank-Other")):
		store.add(
			"Account",
			name=bank,
			company=company,
			account_currency="PHP",
			is_group=0,
			account_type="Bank",
			disabled=0,
		)
	store.add(
		"Account",
		name=ALLOWED_ACCOUNT,
		company="ASL",
		account_currency="PHP",
		is_group=0,
		account_type="Receivable",
		disabled=0,
	)
	store.add(
		"Account",
		name=SECRET_ACCOUNT,
		company="ASL",
		account_currency="PHP",
		is_group=0,
		account_type="Receivable",
		disabled=0,
	)
	store.add(
		"Account",
		name="Receivable-Other",
		company="OTHER",
		account_currency="PHP",
		is_group=0,
		account_type="Receivable",
		disabled=0,
	)
	store.add(
		"Account",
		name=SUPPLIER_SECRET_ACCOUNT,
		company="ASL",
		account_currency="PHP",
		is_group=0,
		account_type="Payable",
		disabled=0,
	)
	store.add(
		"Account",
		name="Payable-Header",
		company="ASL",
		account_currency="PHP",
		is_group=0,
		account_type="Payable",
		disabled=0,
	)
	store.add(
		"Account",
		name="Payable-Visible",
		company="ASL",
		account_currency="PHP",
		is_group=0,
		account_type="Payable",
		disabled=0,
	)
	store.add("Customer", name="Visible Customer")
	store.add("Customer", name="Hidden Customer")
	store.add("Supplier", name="Visible Supplier")
	store.add("Supplier", name="Hidden Supplier")


def _sales(name, customer, company, account, outstanding, currency="PHP", posting="2024-01-01"):
	sys.modules["frappe"]._store.add(
		"Sales Invoice",
		name=name,
		customer=customer,
		company=company,
		debit_to=account,
		currency=currency,
		conversion_rate=1,
		outstanding_amount=outstanding,
		rounded_total=outstanding,
		grand_total=outstanding,
		posting_date=posting,
		docstatus=1,
	)


def _purchase(name, supplier, account, outstanding):
	sys.modules["frappe"]._store.add(
		"Purchase Invoice",
		name=name,
		supplier=supplier,
		company="ASL",
		credit_to=account,
		currency="PHP",
		conversion_rate=1,
		outstanding_amount=outstanding,
		rounded_total=outstanding,
		grand_total=outstanding,
		posting_date="2024-01-02",
		docstatus=1,
	)


class OutstandingInvoicePermissionTest(unittest.TestCase):
	def setUp(self):
		store = sys.modules["frappe"]._store
		store.docs.clear()
		store.users.clear()
		store.built.clear()
		store.user = None
		_ledger()
		_sales(ALLOWED_NAME, "Visible Customer", "ASL", ALLOWED_ACCOUNT, ALLOWED_AMOUNT)
		_sales(SECRET_NAME, "Visible Customer", "ASL", SECRET_ACCOUNT, 86421.37, posting="2019-08-08")
		_sales("SINV-OTHER", "Visible Customer", "OTHER", "Receivable-Other", 77777.01, posting="2019-09-09")
		_sales(
			"SINV-HIDDEN-CUSTOMER", "Hidden Customer", "ASL", SECRET_ACCOUNT, 86421.37, posting="2019-08-08"
		)
		_purchase(SUPPLIER_SECRET_NAME, "Hidden Supplier", SUPPLIER_SECRET_ACCOUNT, 97531.42)
		_purchase("PINV-ALLOWED", "Visible Supplier", "Payable-Visible", 20)
		sys.modules["frappe"]._store.add(
			"Journal Entry Account",
			name="JEA-SECRET",
			parent="JE-SECRET",
			parenttype="Journal Entry",
			party_type="Customer",
			party="Hidden Customer",
			account_currency=SECRET_CURRENCY,
			debit_in_account_currency=13579.24,
			credit_in_account_currency=0,
		)
		sys.modules["frappe"]._store.add(
			"Dunning",
			name="DUN-SECRET",
			customer="Hidden Customer",
			company="ASL",
			currency=SECRET_CURRENCY,
			grand_total=24680.13,
			dunning_amount=24680.13,
		)
		sys.modules["frappe"]._store.add(
			"Sales Order",
			name="SO-SECRET",
			customer="Hidden Customer",
			company="ASL",
			currency=SECRET_CURRENCY,
			rounded_total=11111.11,
			grand_total=11111.11,
			conversion_rate=1,
		)
		sys.modules["frappe"]._store.add(
			"Purchase Order",
			name="PO-SECRET",
			supplier="Hidden Supplier",
			company="ASL",
			currency=SECRET_CURRENCY,
			rounded_total=22222.22,
			grand_total=22222.22,
			conversion_rate=1,
		)
		sys.modules["frappe"]._store.add(
			"Expense Claim",
			name="EC-SECRET",
			employee="Hidden Employee",
			company="ASL",
			currency=SECRET_CURRENCY,
			grand_total=33333.33,
			conversion_rate=1,
		)
		_user("clerk", ["Payment Entry"])
		_user(
			"collector",
			["Payment Entry", "Sales Invoice", "Customer", "Company", "Account"],
			{"Sales Invoice": [{"doc": ALLOWED_NAME, "applicable_for": ""}]},
		)
		_user(
			"company_clerk",
			["Payment Entry", "Sales Invoice", "Customer", "Company", "Account"],
			{"Company": [{"doc": "ASL", "applicable_for": ""}]},
		)
		_user(
			"buyer",
			["Payment Entry", "Purchase Invoice", "Supplier", "Company", "Account"],
			{"Supplier": [{"doc": "Visible Supplier", "applicable_for": ""}]},
		)
		_user(
			"cashier",
			[
				"Payment Entry",
				"Sales Invoice",
				"Purchase Invoice",
				"Customer",
				"Supplier",
				"Company",
				"Account",
			],
		)

	def assert_not_disclosed(self, result, caught, secrets):
		text = _texts(result, caught)
		for secret in secrets:
			self.assertNotIn(
				secret,
				text,
				f"{secret} was disclosed to a caller who may not read that document",
			)

	def test_guest_and_user_without_payment_read_learn_nothing(self):
		self.assertTrue(desk.outstanding_invoices._frappe_whitelisted)
		self.assertFalse(desk.outstanding_invoices._frappe_allow_guest)
		self.assertTrue(desk.preview._frappe_whitelisted)
		self.assertTrue(references.invoice_currency_for_references._frappe_whitelisted)
		with self.assertRaises(_frappe.PermissionError):
			_call(desk.outstanding_invoices, "Guest", **_outstanding_args("Visible Customer"))
		_user("nobody", ["Sales Invoice"])
		with self.assertRaises(_frappe.PermissionError):
			_call(desk.outstanding_invoices, "nobody", **_outstanding_args("Visible Customer"))

	def test_payment_reader_without_invoice_role_does_not_receive_open_invoices(self):
		result, caught = _invoke(
			lambda: _call(desk.outstanding_invoices, "clerk", **_outstanding_args("Visible Customer"))
		)
		self.assert_not_disclosed(result, caught, _customer_secrets())
		self._no_secret_side_effect(_customer_secrets())

	def test_user_permission_on_one_invoice_does_not_authorize_another(self):
		"""Read on one invoice of the customer must not return the other invoice.

		A doctype-level Sales Invoice check, or a check of SINV-ALLOWED only,
		still fails: the query is for the customer, and SINV-SECRET-9f3 is a
		different document.
		"""
		result, caught = _invoke(
			lambda: _call(desk.outstanding_invoices, "collector", **_outstanding_args("Visible Customer"))
		)
		self.assert_not_disclosed(result, caught, _customer_secrets())
		self.assertIsNone(caught)
		self.assertIn(ALLOWED_NAME, repr(result))
		self.assertIn(str(ALLOWED_AMOUNT), repr(result))
		self.assertNotIn("2019-08-08", repr(result))

	def test_company_user_permission_hides_the_other_company(self):
		result, caught = _invoke(
			lambda: _call(
				desk.outstanding_invoices,
				"company_clerk",
				**_outstanding_args("Visible Customer", company="OTHER", bank="Bank-Other"),
			)
		)
		self.assert_not_disclosed(
			result, caught, ["SINV-OTHER", "77777.01", "Receivable-Other", "2019-09-09"]
		)

	def test_supplier_user_permission_hides_the_other_supplier(self):
		result, caught = _invoke(
			lambda: _call(
				desk.outstanding_invoices,
				"buyer",
				**_outstanding_args("Hidden Supplier", party_type="Supplier", payment_type="Pay"),
			)
		)
		self.assert_not_disclosed(
			result,
			caught,
			[SUPPLIER_SECRET_NAME, SUPPLIER_SECRET_AMOUNT, SUPPLIER_SECRET_ACCOUNT],
		)

	def test_permitted_invoices_are_still_returned(self):
		customer = _call(desk.outstanding_invoices, "cashier", **_outstanding_args("Visible Customer"))
		names = [row["reference_name"] for row in customer["references"]]
		self.assertIn(ALLOWED_NAME, names)
		self.assertEqual(
			next(row for row in customer["references"] if row["reference_name"] == ALLOWED_NAME)[
				"outstanding_amount"
			],
			ALLOWED_AMOUNT,
		)
		supplier = _call(
			desk.outstanding_invoices,
			"buyer",
			**_outstanding_args("Visible Supplier", party_type="Supplier", payment_type="Pay"),
		)
		self.assertEqual(
			[row["reference_name"] for row in supplier["references"]],
			["PINV-ALLOWED"],
		)

	def test_preview_does_not_copy_a_hidden_invoice_onto_the_payment(self):
		"""preview is whitelisted with the same Payment Entry read check and loads the invoice."""
		payload = _payment_payload(SUPPLIER_SECRET_NAME, "Hidden Supplier")
		result, caught = _invoke(lambda: _call(desk.preview, "clerk", payment=payload))
		self.assert_not_disclosed(
			result,
			caught,
			[SUPPLIER_SECRET_AMOUNT, SUPPLIER_SECRET_ACCOUNT],
		)
		self._no_secret_side_effect([SUPPLIER_SECRET_AMOUNT, SUPPLIER_SECRET_ACCOUNT])

	def test_preview_still_allocates_an_invoice_the_caller_may_read(self):
		result = _call(desk.preview, "cashier", payment=_payment_payload("PINV-ALLOWED", "Visible Supplier"))
		refs = result["references"]
		self.assertEqual(refs[0]["reference_name"], "PINV-ALLOWED")
		self.assertEqual(refs[0]["outstanding_amount"], 20)
		self.assertEqual(refs[0]["hero_account"], "Payable-Visible")

	def test_reference_currency_does_not_reveal_hidden_documents(self):
		"""Same Payment Entry read gate, then db.get_all on each reference doctype."""
		cases = (
			("Sales Invoice", SECRET_NAME, "Customer", "Hidden Customer", (SECRET_AMOUNT,)),
			(
				"Purchase Invoice",
				SUPPLIER_SECRET_NAME,
				"Supplier",
				"Hidden Supplier",
				(SUPPLIER_SECRET_AMOUNT,),
			),
			(
				"Journal Entry",
				"JE-SECRET",
				"Customer",
				"Hidden Customer",
				(JOURNAL_SECRET_AMOUNT, SECRET_CURRENCY),
			),
			(
				"Dunning",
				"DUN-SECRET",
				"Customer",
				"Hidden Customer",
				(DUNNING_SECRET_AMOUNT, SECRET_CURRENCY),
			),
			("Sales Order", "SO-SECRET", "Customer", "Hidden Customer", ("11111.11", SECRET_CURRENCY)),
			("Purchase Order", "PO-SECRET", "Supplier", "Hidden Supplier", ("22222.22", SECRET_CURRENCY)),
			("Expense Claim", "EC-SECRET", "Employee", "Hidden Employee", ("33333.33", SECRET_CURRENCY)),
		)
		for doctype, name, party_type, party, secrets in cases:
			with self.subTest(doctype=doctype):
				result, caught = _invoke(
					lambda doctype=doctype, name=name, party_type=party_type, party=party: _call(
						references.invoice_currency_for_references,
						"collector",
						party_type=party_type,
						party=party,
						references=[{"reference_doctype": doctype, "reference_name": name}],
					)
				)
				self.assert_not_disclosed(result, caught, secrets)

	def test_reference_currency_still_returns_a_readable_invoice(self):
		result = _call(
			references.invoice_currency_for_references,
			"cashier",
			party_type="Customer",
			party="Visible Customer",
			references=[{"reference_doctype": "Sales Invoice", "reference_name": ALLOWED_NAME}],
		)
		self.assertEqual(result[0]["hero_invoice_currency"], "PHP")
		self.assertEqual(result[0]["hero_invoice_amount"], ALLOWED_AMOUNT)

	def _no_secret_side_effect(self, secrets):
		text = _texts(None, None)
		for secret in secrets:
			self.assertNotIn(secret, text)


def _invoke(fn):
	try:
		return fn(), None
	except Exception as exc:
		return None, exc


def _customer_secrets():
	return [SECRET_NAME, SECRET_AMOUNT, SECRET_ACCOUNT, "2019-08-08"]


def _outstanding_args(party, party_type="Customer", payment_type="Receive", company="ASL", bank="Bank-PHP"):
	return {
		"company": company,
		"party_type": party_type,
		"party": party,
		"posting_date": POSTING,
		"payment_type": payment_type,
		"bank_account": bank,
	}


def _payment_payload(invoice, supplier):
	return {
		"doctype": "Payment Entry",
		"docstatus": 0,
		"payment_type": "Pay",
		"party_type": "Supplier",
		"party": supplier,
		"company": "ASL",
		"posting_date": POSTING,
		"paid_from": "Bank-PHP",
		"paid_to": "Payable-Header",
		"paid_amount": 10,
		"references": [
			{
				"reference_doctype": "Purchase Invoice",
				"reference_name": invoice,
				"hero_allocated_invoice_amount": 10,
				"allocated_amount": 10,
			}
		],
	}


if __name__ == "__main__":
	unittest.main()
