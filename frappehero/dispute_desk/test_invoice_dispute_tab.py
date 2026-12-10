# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Credit figures on the Sales Invoice dispute tab follow the caller's permissions.

A logged-in user who can read one non-submitted Sales Invoice can pass another
customer and company. These tests call the whitelisted method and require that
the credit limit, bypass flag, currency, and outstanding in the response belong
to a customer and company that user can read.

The Frappe and ERPNext processes are not installed here. The stand-in below
follows the copies read for this suite:

- frappe 16.63.0 ``frappe/__init__.py`` whitelist, ``is_whitelisted``, ``call``
  / ``get_newargs``, ``has_permission``, ``get_all`` (forces ``ignore_permissions``)
- frappe 16.63.0 ``frappe/handler.py`` ``execute_cmd``
- frappe 16.63.0 ``frappe/permissions.py`` ``has_permission``, ``get_doc_permissions``,
  ``has_user_permission``
- frappe 16.63.0 ``frappe/database/database.py`` ``sql``, ``get_value``, ``exists``
  (no permission argument)
- frappe 16.63.0 ``frappe/client.py`` ``get_value`` (the HTTP method does check;
  ``frappe.db.get_value`` does not)
- erpnext 16.63.0 ``erpnext/selling/doctype/customer/customer.py``
  ``get_customer_outstanding`` (GL sum plus sales-order and delivery outstanding,
  no permission check)
- erpnext 16.63.0 Sales Invoice, Customer, and Company DocType permission rows
"""

import builtins
import inspect
import sys
import types
import unittest
from contextlib import contextmanager

frappe = types.ModuleType("frappe")
frappe.whitelisted = set()
frappe.guest_methods = set()
frappe.whitelist_methods = {}


class PermissionError(Exception):
	pass


class ValidationError(Exception):
	pass


class Session:
	def __getitem__(self, key):
		if key == "user":
			return STATE["user"]
		raise KeyError(key)

	@property
	def user(self):
		return STATE["user"]


def _(message):
	return message


def whitelist(allow_guest=False, xss_safe=False, methods=None):
	"""Same registration rules as ``frappe.whitelist`` in frappe 16.63.0."""

	def inner(fn):
		frappe.whitelisted.add(fn)
		frappe.whitelist_methods[fn] = {"allow_guest": allow_guest, "methods": methods}
		if allow_guest:
			frappe.guest_methods.add(fn)
		return fn

	return inner


def throw(msg, exc=ValidationError, **kwargs):
	if isinstance(exc, type):
		raise exc(msg)
	raise exc


def is_whitelisted(method):
	"""Guest gate from ``frappe.is_whitelisted`` (frappe 16.63.0)."""
	is_guest = frappe.session["user"] == "Guest"
	if method not in frappe.whitelisted or (is_guest and method not in frappe.guest_methods):
		raise PermissionError("You are not permitted to access this resource. Login to access")


def dispatch(method, form):
	"""``handler.execute_cmd`` then ``frappe.call`` for one whitelisted method.

	``form`` is the request dict, including ``cmd``. Unknown keys are dropped,
	and ``ignore_permissions`` and ``flags`` are removed, matching ``get_newargs``.
	"""
	is_whitelisted(method)
	allowed = inspect.signature(method).parameters
	kwargs = {key: value for key, value in form.items() if key in allowed}
	kwargs.pop("ignore_permissions", None)
	kwargs.pop("flags", None)
	return method(**kwargs)


class Row(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc


class Meta:
	def __init__(self, doctype):
		self.name = doctype
		self.issingle = False
		self.is_tree = False
		self.fields = FIELDS.get(doctype, set())

	def has_field(self, fieldname):
		return fieldname in self.fields


def get_meta(doctype):
	return Meta(doctype)


# Permlevel 0 rows from erpnext 16.63.0 DocType JSON.
# Sales User can read Customer and Company, and cannot read Sales Invoice.
ROLE_PERMS = {
	"Sales Invoice": {
		"Accounts User": {"read": 1, "write": 1, "create": 1, "submit": 1},
		"Accounts Manager": {"read": 1, "write": 1, "create": 1, "submit": 1},
	},
	"Customer": {
		"Sales User": {"read": 1, "write": 1, "create": 1},
		"Sales Manager": {"read": 1},
		"Accounts User": {"read": 1},
		"Accounts Manager": {"read": 1},
	},
	"Company": {
		"Accounts User": {"read": 1},
		"Sales User": {"read": 1},
		"Accounts Manager": {"read": 1},
		"System Manager": {"read": 1, "write": 1, "create": 1},
	},
}

# Sales Invoice link fields that User Permissions apply to. Neither sets
# ignore_user_permissions in erpnext 16.63.0.
LINK_FIELDS = {
	"Sales Invoice": (("customer", "Customer"), ("company", "Company")),
}

FIELDS = {
	"Sales Invoice": {"customer", "company", "is_return", "return_against", "on_hold", "is_on_hold"},
	"Company": {"credit_limit", "default_currency"},
	"Customer": {"customer_name"},
}

OWN = "Own Customer"
HIDDEN = "Hidden Customer"
ALLOWED_CO = "Allowed Co"
SECRET_CO = "Secret Co"

# Distinct from the caller's own customer so a response cannot match both.
HIDDEN_LIMIT = 777001.25
HIDDEN_OUTSTANDING = 888002.5
SECRET_LIMIT = 666003.75
SECRET_OUTSTANDING = 555004.5
SECRET_CURRENCY = "ZZZ"
OWN_LIMIT = 100.0
OWN_OUTSTANDING = 15.0
OWN_CURRENCY = "USD"

STATE = {
	"user": "accounts.user@example.com",
	"roles": {"Accounts User"},
	# User Permissions: this accounts user may open one customer and one company.
	"user_permissions": {
		"Customer": {OWN},
		"Company": {ALLOWED_CO},
	},
}


def _role_allows(doctype, ptype, user):
	if user == "Administrator":
		return True
	for role in STATE["roles"]:
		if ROLE_PERMS.get(doctype, {}).get(role, {}).get(ptype):
			return True
	return False


def _allowed_names(user, doctype):
	"""Names a User Permission rule allows.

	``None`` means there is no rule for this DocType. An empty set means the
	rule list produced no applicable names, which ``has_user_permission`` does
	not treat as a denial.
	"""
	rules = STATE["user_permissions"]
	if not rules or doctype not in rules:
		return None
	return set(rules[doctype])


def _link_allows(doctype, record, user):
	for fieldname, target in LINK_FIELDS.get(doctype, ()):
		allowed = _allowed_names(user, target)
		if not allowed:
			continue
		if str(record.get(fieldname) or "") not in allowed:
			return False
	return True


def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
	"""Document and role check from frappe 16.63.0 ``permissions.has_permission``.

	The result is computed from the name passed in. It does not authorize a
	later read of a different name.
	"""
	user = user or STATE["user"]
	if user == "Administrator":
		allowed = True
	elif not doc:
		allowed = _role_allows(doctype, ptype, user)
	else:
		name = doc if isinstance(doc, str) else doc.get("name")
		record = _find(doctype, name)
		allowed = bool(record) and _role_allows(doctype, ptype, user)
		if allowed:
			permitted_names = _allowed_names(user, doctype)
			if permitted_names and str(name) not in permitted_names:
				allowed = False
		if allowed and record and not _link_allows(doctype, record, user):
			allowed = False
	if throw and not allowed:
		raise PermissionError(f"No permission for {doctype}")
	return bool(allowed)


def _find(doctype, name):
	for row in STORE.get(doctype, []):
		if row.get("name") == name:
			return row
	return None


def _match(doctype, filters):
	rows = list(STORE.get(doctype, []))
	if filters is None:
		return rows
	if isinstance(filters, str):
		return [row for row in rows if row.get("name") == filters]
	if isinstance(filters, dict):
		matched = []
		for row in rows:
			if all(row.get(key) == value for key, value in filters.items()):
				matched.append(row)
		return matched
	raise AssertionError(f"unsupported filters {filters!r}")


def _row_values(row, fieldname, as_dict):
	if isinstance(fieldname, (list, tuple)):
		data = {field: row.get(field) for field in fieldname}
		return Row(data) if as_dict else tuple(data[field] for field in fieldname)
	return row.get(fieldname)


class Database:
	"""``frappe.db`` methods used by the dispute tab. None of them check permissions."""

	def table_exists(self, doctype):
		return doctype in STORE

	def exists(self, doctype, name=None, cache=False, debug=False):
		rows = _match(doctype, name)
		if not rows:
			return None
		return rows[0].get("name") or True

	def get_value(self, doctype, filters=None, fieldname="name", ignore=False, as_dict=False, **kwargs):
		rows = _match(doctype, filters)
		if not rows:
			return None
		return _row_values(rows[0], fieldname, as_dict)

	def sql(self, query, values=None, **kwargs):
		"""Run the GL outstanding query. No permission predicate is added.

		This is the statement in erpnext 16.63.0 ``get_customer_outstanding``.
		``values`` are ``(customer, company)``.
		"""
		text = str(query)
		if "tabGL Entry" not in text or "party_type = 'Customer'" not in text:
			raise AssertionError(f"unexpected sql: {text}")
		customer, company = values
		total = 0.0
		for entry in GL_ENTRIES:
			if entry["party_type"] != "Customer" or entry["is_cancelled"]:
				continue
			if entry["party"] != customer or entry["company"] != company:
				continue
			total += float(entry["debit"]) - float(entry["credit"])
		return ((total,),)


def get_list(doctype, *args, **kwargs):
	"""Permission-aware list. ``get_all`` forces the ignore flag before calling this."""
	filters = kwargs.get("filters")
	fields = kwargs.get("fields") or ["name"]
	ignore_permissions = kwargs.get("ignore_permissions", False)
	rows = []
	for source in _match(doctype, filters):
		if not ignore_permissions:
			if not has_permission(doctype, "read", source.get("name")):
				continue
		rows.append(Row({field: source.get(field) for field in fields}))
	return rows


def get_all(doctype, *args, **kwargs):
	"""frappe 16.63.0 ``get_all`` always sets ``ignore_permissions``."""
	kwargs["ignore_permissions"] = True
	return get_list(doctype, *args, **kwargs)


def get_doc(doctype, name):
	record = _find(doctype, name)
	if record is None:
		raise PermissionError(f"missing {doctype} {name}")

	class Doc:
		def __init__(self, data):
			self._data = dict(data)
			for key, value in data.items():
				setattr(self, key, value)

		def get(self, key, default=None):
			return self._data.get(key, default)

	return Doc(record)


def _component_outstanding(rows, customer, company):
	"""Sales-order and delivery outstanding added by ``get_customer_outstanding``.

	The real queries (erpnext 16.63.0 customer.py, sales-order helper and the
	delivery-note query) filter by customer, company, and docstatus. They do
	not call ``has_permission``. The rows here are that outstanding, already
	reduced the way those queries reduce it.
	"""
	total = 0.0
	for row in rows:
		if row["customer"] == customer and row["company"] == company:
			total += float(row["outstanding"])
	return total


def get_customer_outstanding(customer, company, ignore_outstanding_sales_order=False, cost_center=None):
	"""Stand-in for erpnext 16.63.0 ``get_customer_outstanding``.

	The GL leg is the same ``frappe.db.sql`` call. Sales-order and unbilled
	delivery outstanding are added afterwards, still with no permission check.
	"""
	cond = ""
	if cost_center:
		raise AssertionError("cost center was not part of this call")
	outstanding_based_on_gle = frappe.db.sql(
		f"""
		select sum(debit) - sum(credit)
		from `tabGL Entry` where party_type = 'Customer'
		and is_cancelled = 0 and party = %s
		and company=%s {cond}""",
		(customer, company),
	)
	gle = float(outstanding_based_on_gle[0][0]) if outstanding_based_on_gle else 0.0
	sales_orders = _component_outstanding(SALES_ORDER_OUTSTANDING, customer, company)
	deliveries = _component_outstanding(DELIVERY_OUTSTANDING, customer, company)
	return gle + sales_orders + deliveries


def _install_erpnext():
	names = [
		"erpnext",
		"erpnext.selling",
		"erpnext.selling.doctype",
		"erpnext.selling.doctype.customer",
		"erpnext.selling.doctype.customer.customer",
	]
	for name in names:
		module = sys.modules.get(name)
		if module is None:
			module = types.ModuleType(name)
			module.__path__ = []
			module.__package__ = name
			sys.modules[name] = module
	customer = sys.modules["erpnext.selling.doctype.customer.customer"]
	customer.get_customer_outstanding = get_customer_outstanding


@contextmanager
def ledger_backend(backend):
	if backend == "erpnext":
		_install_erpnext()
		yield
		return
	saved = {
		key: sys.modules.pop(key)
		for key in list(sys.modules)
		if key == "erpnext" or key.startswith("erpnext.")
	}
	real_import = builtins.__import__

	def blocked(name, globals=None, locals=None, fromlist=(), level=0):
		if name == "erpnext" or name.startswith("erpnext."):
			raise ImportError(name)
		return real_import(name, globals, locals, fromlist, level)

	builtins.__import__ = blocked
	try:
		yield
	finally:
		builtins.__import__ = real_import
		sys.modules.update(saved)


def _credit(parent, company, limit, bypass):
	return {
		"parent": parent,
		"parenttype": "Customer",
		"company": company,
		"credit_limit": limit,
		"bypass_credit_limit_check": bypass,
	}


def _company(name, currency):
	return {"name": name, "credit_limit": 0, "default_currency": currency}


def _invoice(name, customer, company, docstatus, outstanding=0):
	return {
		"name": name,
		"customer": customer,
		"company": company,
		"docstatus": docstatus,
		"outstanding_amount": outstanding,
		"is_return": 0,
		"return_against": None,
		"on_hold": 0,
		"is_on_hold": 0,
	}


def _gl(party, company, debit):
	return {
		"party_type": "Customer",
		"party": party,
		"company": company,
		"debit": debit,
		"credit": 0,
		"is_cancelled": 0,
	}


STORE = {
	"Customer Credit Limit": [
		_credit(OWN, ALLOWED_CO, OWN_LIMIT, 0),
		_credit(HIDDEN, ALLOWED_CO, HIDDEN_LIMIT, 1),
		_credit(OWN, SECRET_CO, SECRET_LIMIT, 1),
		_credit(HIDDEN, SECRET_CO, SECRET_LIMIT, 1),
	],
	"Company": [
		_company(ALLOWED_CO, OWN_CURRENCY),
		_company(SECRET_CO, SECRET_CURRENCY),
	],
	"Customer": [
		{"name": OWN, "customer_name": "Own"},
		{"name": HIDDEN, "customer_name": "Hidden"},
	],
	"Sales Invoice": [
		_invoice("SINV-DRAFT", OWN, ALLOWED_CO, 0),
		_invoice("SINV-CANCEL", OWN, ALLOWED_CO, 2),
		_invoice("SINV-SUBMIT", OWN, ALLOWED_CO, 1),
		_invoice("SINV-HIDDEN-DRAFT", HIDDEN, ALLOWED_CO, 0),
		_invoice("SINV-HIDDEN-SUBMIT", HIDDEN, ALLOWED_CO, 1),
		_invoice("SINV-OWN-BAL", OWN, ALLOWED_CO, 1, OWN_OUTSTANDING),
		_invoice("SINV-HIDDEN-BAL", HIDDEN, ALLOWED_CO, 1, HIDDEN_OUTSTANDING),
		_invoice("SINV-SECRET-BAL", OWN, SECRET_CO, 1, SECRET_OUTSTANDING),
	],
}

GL_ENTRIES = [
	_gl(OWN, ALLOWED_CO, OWN_OUTSTANDING),
	_gl(HIDDEN, ALLOWED_CO, HIDDEN_OUTSTANDING),
	_gl(OWN, SECRET_CO, SECRET_OUTSTANDING),
	_gl(HIDDEN, SECRET_CO, SECRET_OUTSTANDING),
]
SALES_ORDER_OUTSTANDING = []
DELIVERY_OUTSTANDING = []

frappe.PermissionError = PermissionError
frappe.ValidationError = ValidationError
frappe.session = Session()
frappe._ = _
frappe.whitelist = whitelist
frappe.throw = throw
frappe.has_permission = has_permission
frappe.get_meta = get_meta
frappe.get_doc = get_doc
frappe.get_all = get_all
frappe.get_list = get_list
frappe.db = Database()
utils = types.ModuleType("frappe.utils")
utils.today = lambda: "2026-12-10"
frappe.utils = utils
sys.modules["frappe"] = frappe
sys.modules["frappe.utils"] = utils
_install_erpnext()

from frappehero.dispute_desk.api import invoice_dispute_tab  # noqa: E402

CMD = "frappehero.dispute_desk.api.invoice_dispute_tab"
SECRET_NUMBERS = {
	HIDDEN_LIMIT,
	HIDDEN_OUTSTANDING,
	SECRET_LIMIT,
	SECRET_OUTSTANDING,
	round(HIDDEN_LIMIT - HIDDEN_OUTSTANDING, 2),
	round(SECRET_LIMIT - SECRET_OUTSTANDING, 2),
}


def _as_accounts_user():
	STATE["user"] = "accounts.user@example.com"
	STATE["roles"] = {"Accounts User"}
	STATE["user_permissions"] = {"Customer": {OWN}, "Company": {ALLOWED_CO}}


def _as_invoice_reader_without_customer_read():
	"""Sales Invoice read, no Customer role permission, no User Permissions."""
	ROLE_PERMS["Sales Invoice"]["Invoice Reader"] = {"read": 1, "create": 1}
	STATE["user"] = "invoice.reader@example.com"
	STATE["roles"] = {"Invoice Reader"}
	STATE["user_permissions"] = {}


class TestInvoiceDisputeTabCredit(unittest.TestCase):
	def setUp(self):
		_as_accounts_user()
		_install_erpnext()

	def _call(self, backend="erpnext", **fields):
		form = {"cmd": CMD, "ignore_permissions": True, "flags": {"ignore_permissions": True}}
		form.update(fields)
		with ledger_backend(backend):
			try:
				return dispatch(invoice_dispute_tab, form)
			except PermissionError as exc:
				return exc

	def _assert_no_foreign_credit(self, result):
		if isinstance(result, PermissionError):
			return
		self.assertIsInstance(result, dict)
		for field in ("credit_limit", "outstanding", "available", "currency"):
			self.assertNotIn(result.get(field), SECRET_NUMBERS, field)
		self.assertNotEqual(result.get("currency"), SECRET_CURRENCY)
		self.assertNotEqual(result.get("bypass_credit_limit_check"), 1)

	def test_method_is_whitelisted_for_a_logged_in_user_only(self):
		self.assertIn(invoice_dispute_tab, frappe.whitelisted)
		self.assertNotIn(invoice_dispute_tab, frappe.guest_methods)
		self.assertFalse(frappe.whitelist_methods[invoice_dispute_tab]["allow_guest"])

	def test_guest_is_rejected_before_the_method_runs(self):
		STATE["user"] = "Guest"
		result = self._call(sales_invoice="SINV-DRAFT", customer=HIDDEN, company=ALLOWED_CO)
		self.assertIsInstance(result, PermissionError)

	def test_sales_invoice_read_is_required(self):
		STATE["roles"] = {"Sales User"}
		result = self._call(sales_invoice="SINV-DRAFT", customer=OWN, company=ALLOWED_CO)
		self.assertIsInstance(result, PermissionError)

	def test_unreadable_invoice_is_rejected(self):
		# User Permissions on Customer deny this invoice through its customer link.
		result = self._call(sales_invoice="SINV-HIDDEN-DRAFT", customer=HIDDEN, company=ALLOWED_CO)
		self.assertIsInstance(result, PermissionError)
		self._assert_no_foreign_credit(result)

	def test_readable_draft_still_returns_that_customers_credit(self):
		for backend in ("erpnext", "invoices"):
			with self.subTest(backend=backend):
				result = self._call(
					backend,
					sales_invoice="SINV-DRAFT",
					customer=OWN,
					company=ALLOWED_CO,
				)
				self.assertEqual(result["credit_limit"], OWN_LIMIT)
				self.assertEqual(result["outstanding"], OWN_OUTSTANDING)
				self.assertEqual(result["bypass_credit_limit_check"], 0)
				self.assertEqual(result["currency"], OWN_CURRENCY)
				self._assert_no_foreign_credit(result)

	def test_unsaved_invoice_hides_an_unreadable_customer(self):
		for backend in ("erpnext", "invoices"):
			with self.subTest(backend=backend):
				result = self._call(backend, sales_invoice="", customer=HIDDEN, company=ALLOWED_CO)
				self._assert_no_foreign_credit(result)
				if not isinstance(result, PermissionError):
					self.assertIsNone(result["credit_limit"])
					self.assertEqual(result["outstanding"], 0)

	def test_draft_does_not_disclose_a_customer_hidden_by_user_permissions(self):
		for backend in ("erpnext", "invoices"):
			with self.subTest(backend=backend):
				result = self._call(
					backend,
					sales_invoice="SINV-DRAFT",
					customer=HIDDEN,
					company=ALLOWED_CO,
				)
				self._assert_no_foreign_credit(result)

	def test_cancelled_invoice_does_not_disclose_a_customer_hidden_by_user_permissions(self):
		for backend in ("erpnext", "invoices"):
			with self.subTest(backend=backend):
				result = self._call(
					backend,
					sales_invoice="SINV-CANCEL",
					customer=HIDDEN,
					company=ALLOWED_CO,
				)
				self._assert_no_foreign_credit(result)

	def test_draft_does_not_disclose_a_company_hidden_by_user_permissions(self):
		for backend in ("erpnext", "invoices"):
			with self.subTest(backend=backend):
				result = self._call(
					backend,
					sales_invoice="SINV-DRAFT",
					customer=OWN,
					company=SECRET_CO,
				)
				self._assert_no_foreign_credit(result)

	def test_submitted_invoice_does_not_switch_to_an_unreadable_customer(self):
		result = self._call(sales_invoice="SINV-SUBMIT", customer=HIDDEN, company=SECRET_CO)
		self._assert_no_foreign_credit(result)
		if not isinstance(result, PermissionError):
			self.assertEqual(result["credit_limit"], OWN_LIMIT)
			self.assertEqual(result["outstanding"], OWN_OUTSTANDING)
			self.assertEqual(result["currency"], OWN_CURRENCY)

	def test_missing_customer_read_hides_the_draft_invoice_customer(self):
		_as_invoice_reader_without_customer_read()
		for customer in (HIDDEN, "", None):
			for backend in ("erpnext", "invoices"):
				with self.subTest(customer=customer, backend=backend):
					result = self._call(
						backend,
						sales_invoice="SINV-HIDDEN-DRAFT",
						customer=customer,
						company=ALLOWED_CO,
					)
					self._assert_no_foreign_credit(result)

	def test_missing_customer_read_hides_the_submitted_invoice_customer(self):
		_as_invoice_reader_without_customer_read()
		for backend in ("erpnext", "invoices"):
			with self.subTest(backend=backend):
				result = self._call(
					backend,
					sales_invoice="SINV-HIDDEN-SUBMIT",
					customer=OWN,
					company=ALLOWED_CO,
				)
				self._assert_no_foreign_credit(result)

	def test_authorization_of_the_invoice_customer_does_not_authorize_the_request_customer(self):
		"""The readable customer on the draft is not the customer whose credit is asked for.

		A check against the invoice's customer, followed by a read of the
		caller-supplied customer, still discloses the hidden figures.
		"""
		result = self._call(sales_invoice="SINV-DRAFT", customer=HIDDEN, company=ALLOWED_CO)
		self._assert_no_foreign_credit(result)
		if not isinstance(result, PermissionError):
			self.assertNotEqual(result.get("credit_limit"), HIDDEN_LIMIT)
			self.assertNotEqual(result.get("outstanding"), HIDDEN_OUTSTANDING)


if __name__ == "__main__":
	unittest.main()
