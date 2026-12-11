# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Authorization tests for the collection desk.

An Accounts User is limited to one company and one customer. The queue, the
customer file, the statement, the statement email, and the call and report
writes must stay inside that limit. Dispute reasons stay hidden because
Accounts User cannot read Hero Dispute.

These tests fail while those methods still return or store the hidden records.
Run them with:

    python3 -m unittest frappehero.collections_desk.test_collection_permissions
"""

import inspect
import json
import sys
import types
import unittest

# Permission behavior this stand-in follows, from the Frappe versions this app
# declares (>=15, <18):
# frappe 15.130.1 frappe/__init__.py get_all forces ignore_permissions.
# frappe 15.130.1 frappe/model/db_query.py skips the read check and user-permission
# match when that flag is set, and frappe/database/database.py get_value does not
# check permissions. frappe 16.65.0 keeps the same get_all flag and
# frappe/database/query.py skips permission conditions when it is set.
# Whitelisted methods are reached through frappe/handler.py execute_cmd, which
# rejects guests and then frappe.call, which drops an ignore_permissions argument
# supplied by the caller. only_for checks the session user's roles outside tests.


ALLOWED_CO = "Allowed Company"
HIDDEN_CO = "Hidden Company"
ALLOWED_CUSTOMER = "Allowed Customer"
HIDDEN_CUSTOMER = "Hidden Customer"
ACCOUNTS_USER = "accounts.user@example.com"
CROSS_INVOICE = "SINV-CROSS"
HIDDEN_CUSTOMER_INVOICE = "SINV-HIDDEN-CUST"
ALLOWED_INVOICE = "SINV-ALLOWED"
CROSS_NOTE = "cross-company-call-note"
HIDDEN_CUSTOMER_NOTE = "hidden-customer-call-note"
CROSS_COLLECTOR = "cross-company-collector@example.com"
HIDDEN_CUSTOMER_COLLECTOR = "hidden-customer-collector@example.com"
CROSS_PROMISE = 4242.42
HIDDEN_CUSTOMER_PROMISE = 3131.31
CROSS_PAYMENT = 6543.21
CROSS_REASON = "cross-dispute-reason-token"
ALLOWED_REASON = "allowed-dispute-reason-token"
CROSS_REPORT = "cross-report-summary-token"
LEAK_RECIPIENT = "leak@example.com"

LINK_FIELDS = {
	"Sales Invoice": (("customer", "Customer"), ("company", "Company")),
	"Payment Entry": (("company", "Company"),),
	"Hero Collection Call": (("customer", "Customer"), ("company", "Company")),
	"Hero Collection Report": (("customer", "Customer"), ("company", "Company")),
	"Hero Dispute": (
		("customer", "Customer"),
		("company", "Company"),
		("sales_invoice", "Sales Invoice"),
	),
	"Customer Credit Limit": (("company", "Company"),),
}

ACCOUNTS_PERMS = {
	"Sales Invoice": {"read", "write", "create", "submit", "report"},
	"Payment Entry": {"read", "write", "create", "submit", "report"},
	"Customer": {"read", "report"},
	"Company": {"read", "report"},
	"Contact": {"read"},
	"Address": {"read"},
	"Contact Phone": {"read"},
	"Contact Email": {"read"},
	"Customer Credit Limit": {"read"},
	"Hero Collection Call": {"read", "write", "create", "report", "email", "print", "export"},
	"Hero Collection Report": {"read", "write", "create", "report", "email", "print", "export"},
}


def _install_frappe():
	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils

	class PermissionError(Exception):
		pass

	class ValidationError(Exception):
		pass

	class _dict(dict):
		def __getattr__(self, name):
			try:
				return self[name]
			except KeyError as exc:
				raise AttributeError(name) from exc

	class Document:
		def __init__(self, data):
			self.__dict__.update(data)
			self.flags = _dict()

		def get(self, key, default=None):
			return self.__dict__.get(key, default)

		def as_dict(self):
			return {key: value for key, value in self.__dict__.items() if key != "flags"}

		def append(self, field, value):
			rows = self.__dict__.setdefault(field, [])
			rows.append(value)

		def insert(self, ignore_permissions=False):
			if not ignore_permissions and not frappe.has_permission(self.doctype, "create", self):
				raise frappe.PermissionError("Not permitted")
			if not self.name:
				self.name = f"{self.doctype}-{len(frappe.db._store) + 1}"
			frappe.db._store[(self.doctype, self.name)] = self.as_dict()
			return self

		def save(self, ignore_permissions=False):
			if not ignore_permissions and not frappe.has_permission(self.doctype, "write", self):
				raise frappe.PermissionError("Not permitted")
			frappe.db._store[(self.doctype, self.name)] = self.as_dict()
			return self

	def _(message):
		return message

	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		def inner(fn):
			frappe.whitelisted.append(fn)
			if allow_guest:
				frappe.guest_methods.append(fn)
			return fn

		return inner

	def only_for(roles, message=False):
		if frappe.session.user == "Administrator":
			return
		if isinstance(roles, str):
			roles = (roles,)
		if set(roles).isdisjoint(frappe.get_roles()):
			raise frappe.PermissionError("Not permitted")

	def throw(message, exc=None, title=None, **kwargs):
		if exc is None:
			exc = ValidationError
		raise exc(message)

	def get_roles(user=None):
		return list(frappe._roles.get(user or frappe.session.user, []))

	def _field(doc, name):
		if isinstance(doc, dict):
			return doc.get(name)
		return getattr(doc, name, None)

	def _allowed(user, linked_doctype, on_doctype):
		rules = frappe._user_permissions.get(user, {}).get(linked_doctype, [])
		if not rules:
			return None
		return [
			rule["doc"]
			for rule in rules
			if not rule.get("applicable_for") or rule.get("applicable_for") == on_doctype
		]

	def _doc_permitted(user, doctype, doc):
		own = _allowed(user, doctype, doctype)
		if own and str(_field(doc, "name") or "") not in own:
			return False
		for fieldname, target in LINK_FIELDS.get(doctype, ()):
			allowed = _allowed(user, target, doctype)
			value = _field(doc, fieldname)
			if allowed and value not in (None, "") and str(value) not in allowed:
				return False
		return True

	def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
		user = user or frappe.session.user
		if user == "Administrator":
			return True
		if not doctype and doc is not None:
			doctype = _field(doc, "doctype")
		if doc is not None and not isinstance(doc, (dict, Document)):
			doc = frappe.get_doc(doctype, doc)
		allowed = ptype in frappe._role_perms.get(user, {}).get(doctype, set())
		if allowed and doc is not None:
			allowed = _doc_permitted(user, doctype, doc)
		if throw and not allowed:
			raise frappe.PermissionError("Not permitted")
		return bool(allowed)

	def _matches(row, filters):
		if not filters:
			return True
		pairs = filters.items() if isinstance(filters, dict) else ((item[0], item[1]) for item in filters)
		for field, expected in pairs:
			value = row.get(field)
			if isinstance(expected, (list, tuple)):
				op, target = expected[0], expected[1]
				if op == "in" and value not in target:
					return False
				if op == ">" and not (value is not None and value > target):
					return False
				if op == "<" and not (value is not None and value < target):
					return False
				if op == ">=" and not (value is not None and str(value) >= str(target)):
					return False
				if op == "<=" and not (value is not None and str(value) <= str(target)):
					return False
				if op == "between" and not (str(target[0]) <= str(value) <= str(target[1])):
					return False
			elif value != expected:
				return False
		return True

	def _rows(doctype, filters):
		if isinstance(filters, str):
			filters = {"name": filters}
		found = []
		for (stored_doctype, name), row in frappe.db._store.items():
			if stored_doctype != doctype:
				continue
			full = dict(row)
			full.setdefault("name", name)
			if _matches(full, filters):
				found.append(full)
		return found

	def get_list(doctype, *args, **kwargs):
		filters = kwargs.get("filters")
		if args:
			filters = args[0]
		ignore = kwargs.get("ignore_permissions", False)
		if not ignore:
			if not has_permission(doctype, "read"):
				raise frappe.PermissionError(f"No permission to read {doctype}")
		matched = []
		for row in _rows(doctype, filters):
			if ignore or _doc_permitted(frappe.session.user, doctype, row):
				matched.append(row)
		limit = kwargs.get("limit") or kwargs.get("limit_page_length") or None
		if limit:
			matched = matched[: int(limit)]
		pluck = kwargs.get("pluck")
		if pluck:
			return [row.get(pluck) for row in matched]
		fields = kwargs.get("fields")
		if isinstance(fields, str):
			fields = [fields]
		out = []
		for row in matched:
			if fields:
				item = {field: row.get(field) for field in fields}
				if "name" not in item and "name" in row:
					item["name"] = row["name"]
			else:
				item = {"name": row.get("name")}
			out.append(_dict(item))
		return out

	def get_all(doctype, *args, **kwargs):
		kwargs["ignore_permissions"] = True
		if "limit_page_length" not in kwargs:
			kwargs["limit_page_length"] = 0
		return get_list(doctype, *args, **kwargs)

	class Database:
		def __init__(self):
			self._store = {}

		def table_exists(self, doctype):
			return True

		def exists(self, doctype, name=None):
			if isinstance(name, dict):
				return bool(_rows(doctype, name))
			return (doctype, name) in self._store

		def get_value(self, doctype, filters, fieldname="name", as_dict=False, **kwargs):
			found = _rows(doctype, filters)
			if not found:
				return None
			row = found[0]
			if isinstance(fieldname, (list, tuple)):
				if as_dict:
					return _dict({field: row.get(field) for field in fieldname})
				return tuple(row.get(field) for field in fieldname)
			if as_dict:
				return _dict({fieldname: row.get(fieldname)})
			return row.get(fieldname)

		def get_all(self, *args, **kwargs):
			return get_all(*args, **kwargs)

	class Meta:
		def has_field(self, fieldname):
			return fieldname in {"default_currency", "default_bank_account", "default_cash_account"}

	def get_doc(doctype, name=None):
		row = dict(frappe.db._store[(doctype, name)])
		row["doctype"] = doctype
		row["name"] = name
		return Document(row)

	def new_doc(doctype):
		return Document({"doctype": doctype, "name": ""})

	def get_meta(doctype):
		return Meta()

	def sendmail(recipients, subject, message, delayed=False, **kwargs):
		frappe.outbox.append(
			{"recipients": list(recipients), "subject": subject, "message": message, "delayed": delayed}
		)

	def call(fn, *args, **kwargs):
		if isinstance(fn, str):
			raise frappe.PermissionError("Missing method")
		kept = {}
		params = inspect.signature(fn).parameters
		for key, value in kwargs.items():
			if key in {"ignore_permissions", "flags", "cmd"}:
				continue
			if key in params:
				kept[key] = value
		return fn(*args, **kept)

	utils.today = lambda: "2026-04-02"
	utils.now = lambda: "2026-04-02 12:00:00"
	frappe.utils = utils
	frappe._ = _
	frappe.PermissionError = PermissionError
	frappe.ValidationError = ValidationError
	frappe.whitelisted = []
	frappe.guest_methods = []
	frappe.whitelist = whitelist
	frappe.only_for = only_for
	frappe.throw = throw
	frappe.get_roles = get_roles
	frappe.has_permission = has_permission
	frappe.get_list = get_list
	frappe.get_all = get_all
	frappe.get_doc = get_doc
	frappe.new_doc = new_doc
	frappe.get_meta = get_meta
	frappe.sendmail = sendmail
	frappe.call = call
	frappe.db = Database()
	frappe.outbox = []
	frappe._roles = {}
	frappe._role_perms = {}
	frappe._user_permissions = {}
	frappe.session = types.SimpleNamespace(user="Guest")
	frappe.flags = _dict()
	frappe.local = types.SimpleNamespace(flags=_dict(in_test=False), session=frappe.session)
	return frappe


frappe = _install_frappe()

from frappehero.collections_desk.api import (  # noqa: E402
	create_report,
	get_client,
	get_queue,
	preview_statement,
	record_payment,
	save_call,
	send_statement,
)


def desk_call(method, **form):
	"""The desk route: reject a guest, then pass the form fields the method accepts."""
	if method not in frappe.whitelisted or (
		frappe.session.user == "Guest" and method not in frappe.guest_methods
	):
		raise frappe.PermissionError("Method not allowed")
	return frappe.call(method, **form)


def _seed():
	frappe.db._store = {}
	frappe.outbox = []
	frappe.session.user = ACCOUNTS_USER
	frappe._roles = {ACCOUNTS_USER: ["Accounts User"]}
	frappe._role_perms = {ACCOUNTS_USER: {doctype: set(perms) for doctype, perms in ACCOUNTS_PERMS.items()}}
	frappe._user_permissions = {
		ACCOUNTS_USER: {
			"Company": [{"doc": ALLOWED_CO, "applicable_for": None}],
			"Customer": [{"doc": ALLOWED_CUSTOMER, "applicable_for": None}],
		}
	}
	docs = [
		{"doctype": "Company", "name": ALLOWED_CO, "default_currency": "PHP", "default_bank_account": "Bank Allowed"},
		{"doctype": "Company", "name": HIDDEN_CO, "default_currency": "PHP", "default_bank_account": "Bank Hidden"},
		{
			"doctype": "Customer",
			"name": ALLOWED_CUSTOMER,
			"customer_name": "Allowed Customer Ltd",
			"customer_group": "Commercial",
			"territory": "North",
			"tax_id": "TAX-ALLOWED-9",
			"disabled": 0,
			"mobile_no": "09170000001",
			"email_id": "allowed.customer@example.com",
			"customer_primary_contact": "CONTACT-ALLOWED",
			"customer_primary_address": "ADDR-ALLOWED",
		},
		{
			"doctype": "Customer",
			"name": HIDDEN_CUSTOMER,
			"customer_name": "Hidden Customer Ltd",
			"customer_group": "Commercial",
			"territory": "South",
			"tax_id": "TAX-HIDDEN-9",
			"disabled": 0,
			"mobile_no": "09170000002",
			"email_id": "hidden.customer@example.com",
		},
		{"doctype": "Contact", "name": "CONTACT-ALLOWED", "phone": "09170000003", "mobile_no": "", "email_id": ""},
		{
			"doctype": "Address",
			"name": "ADDR-ALLOWED",
			"address_line1": "1 Allowed Street",
			"address_line2": "",
			"city": "Manila",
			"state": "",
			"pincode": "",
			"country": "Philippines",
		},
		{
			"doctype": "Customer Credit Limit",
			"name": "CCL-ALLOWED",
			"parent": ALLOWED_CUSTOMER,
			"parenttype": "Customer",
			"company": ALLOWED_CO,
			"credit_limit": 5000,
		},
	]
	invoices = [
		(ALLOWED_INVOICE, ALLOWED_CUSTOMER, ALLOWED_CO, 100),
		(HIDDEN_CUSTOMER_INVOICE, HIDDEN_CUSTOMER, ALLOWED_CO, 777),
		(CROSS_INVOICE, ALLOWED_CUSTOMER, HIDDEN_CO, 888),
		("SINV-HIDDEN-CO", HIDDEN_CUSTOMER, HIDDEN_CO, 999),
	]
	for name, customer, company, outstanding in invoices:
		docs.append(
			{
				"doctype": "Sales Invoice",
				"name": name,
				"customer": customer,
				"company": company,
				"docstatus": 1,
				"posting_date": "2026-03-01",
				"due_date": "2026-03-15",
				"outstanding_amount": outstanding,
				"grand_total": outstanding,
				"debit_to": "Debtors - H",
				"currency": "PHP",
			}
		)
	calls = [
		("CALL-ALLOWED", ALLOWED_CUSTOMER, ALLOWED_CO, "allowed-call-note", ACCOUNTS_USER, 0, ""),
		(
			"CALL-HIDDEN-CUST",
			HIDDEN_CUSTOMER,
			ALLOWED_CO,
			HIDDEN_CUSTOMER_NOTE,
			HIDDEN_CUSTOMER_COLLECTOR,
			HIDDEN_CUSTOMER_PROMISE,
			"2026-04-01",
		),
		(
			"CALL-CROSS",
			ALLOWED_CUSTOMER,
			HIDDEN_CO,
			CROSS_NOTE,
			CROSS_COLLECTOR,
			CROSS_PROMISE,
			"2026-04-01",
		),
	]
	for name, customer, company, notes, collector, promise, promise_date in calls:
		docs.append(
			{
				"doctype": "Hero Collection Call",
				"name": name,
				"customer": customer,
				"company": company,
				"call_datetime": "2026-04-01 09:00:00",
				"direction": "Outbound",
				"phone": "09170000009",
				"contact_person": "Ana",
				"outcome": "Promised" if promise else "Reached",
				"notes": notes,
				"collector": collector,
				"promise_amount": promise,
				"promise_date": promise_date,
				"next_follow_up": "",
				"statement_sent_to": "",
				"statement_sent_on": "",
				"payment_entry": "",
				"collection_report": "",
			}
		)
	docs.extend(
		[
			{
				"doctype": "Payment Entry",
				"name": "PE-ALLOWED",
				"docstatus": 1,
				"company": ALLOWED_CO,
				"party_type": "Customer",
				"party": ALLOWED_CUSTOMER,
				"payment_type": "Receive",
				"posting_date": "2026-03-20",
				"paid_amount": 10,
				"mode_of_payment": "Cash",
			},
			{
				"doctype": "Payment Entry",
				"name": "PE-CROSS",
				"docstatus": 1,
				"company": HIDDEN_CO,
				"party_type": "Customer",
				"party": ALLOWED_CUSTOMER,
				"payment_type": "Receive",
				"posting_date": "2026-03-21",
				"paid_amount": CROSS_PAYMENT,
				"mode_of_payment": "Cash",
			},
			{
				"doctype": "Hero Collection Report",
				"name": "RPT-CROSS",
				"customer": ALLOWED_CUSTOMER,
				"company": HIDDEN_CO,
				"report_type": "Claim",
				"report_date": "2026-03-22",
				"status": "Open",
				"sales_invoice": CROSS_INVOICE,
				"amount": 12,
				"summary": CROSS_REPORT,
				"dispute": "",
				"collection_call": "",
			},
			{
				"doctype": "Hero Dispute",
				"name": "DISP-ALLOWED",
				"company": ALLOWED_CO,
				"customer": ALLOWED_CUSTOMER,
				"sales_invoice": ALLOWED_INVOICE,
				"status": "Open",
				"reason": ALLOWED_REASON,
			},
			{
				"doctype": "Hero Dispute",
				"name": "DISP-CROSS",
				"company": HIDDEN_CO,
				"customer": ALLOWED_CUSTOMER,
				"sales_invoice": CROSS_INVOICE,
				"status": "Open",
				"reason": CROSS_REASON,
			},
		]
	)
	for row in docs:
		stored = dict(row)
		doctype = stored.pop("doctype")
		name = stored.pop("name")
		stored["doctype"] = doctype
		stored["name"] = name
		frappe.db._store[(doctype, name)] = stored


def _blob(payload):
	return json.dumps(payload, default=str)


def _stored(doctype, **match):
	found = []
	for (stored_doctype, name), row in frappe.db._store.items():
		if stored_doctype != doctype:
			continue
		if all(row.get(key) == value for key, value in match.items()):
			found.append(name)
	return found


class TestCollectionPermissions(unittest.TestCase):
	def setUp(self):
		_seed()

	def test_listed_invoices_follow_user_permissions(self):
		opened = frappe.get_all(
			"Sales Invoice",
			filters={"name": CROSS_INVOICE},
			fields=["name", "company"],
		)
		self.assertEqual([row.name for row in opened], [CROSS_INVOICE])
		with self.assertRaises(frappe.PermissionError):
			frappe.get_list("Hero Dispute", filters={"name": "DISP-ALLOWED"}, fields=["name", "reason"])
		visible = frappe.get_list(
			"Sales Invoice",
			filters={"docstatus": 1},
			fields=["name"],
			limit_page_length=0,
		)
		self.assertEqual([row.name for row in visible], [ALLOWED_INVOICE])

	def test_queue_hides_other_customers_and_companies(self):
		own = desk_call(get_queue, company=ALLOWED_CO)
		own_blob = _blob(own)
		self.assertIn(ALLOWED_CUSTOMER, own_blob)
		self.assertNotIn(HIDDEN_CUSTOMER, own_blob)
		self.assertNotIn(str(HIDDEN_CUSTOMER_PROMISE), own_blob)
		self.assertNotIn(HIDDEN_CUSTOMER_COLLECTOR, own_blob)

		try:
			other = desk_call(get_queue, company=HIDDEN_CO)
		except frappe.PermissionError:
			other = None
		if other is not None:
			other_blob = _blob(other)
			self.assertNotIn(HIDDEN_CUSTOMER, other_blob)
			self.assertNotIn(ALLOWED_CUSTOMER, other_blob)
			self.assertNotIn(str(CROSS_PROMISE), other_blob)
			self.assertNotIn(CROSS_COLLECTOR, other_blob)
			self.assertNotIn("888", other_blob)
			self.assertNotIn("999", other_blob)

	def test_client_file_hides_dispute_reasons(self):
		own = desk_call(get_client, company=ALLOWED_CO, customer=ALLOWED_CUSTOMER)
		own_blob = _blob(own)
		self.assertIn(ALLOWED_INVOICE, own_blob)
		self.assertNotIn(ALLOWED_REASON, own_blob)
		self.assertNotIn("DISP-ALLOWED", own_blob)

	def test_client_file_hides_another_company(self):
		try:
			other = desk_call(get_client, company=HIDDEN_CO, customer=ALLOWED_CUSTOMER)
		except frappe.PermissionError:
			other = None
		if other is not None:
			other_blob = _blob(other)
			for secret in (
				CROSS_INVOICE,
				CROSS_NOTE,
				str(CROSS_PAYMENT),
				CROSS_REPORT,
				CROSS_REASON,
				CROSS_COLLECTOR,
				"888",
			):
				self.assertNotIn(secret, other_blob)

		with self.assertRaises(frappe.PermissionError):
			desk_call(get_client, company=ALLOWED_CO, customer=HIDDEN_CUSTOMER)
		self.assertFalse(any("TAX-HIDDEN-9" in message["message"] for message in frappe.outbox))

	def test_statement_preview_stays_inside_the_company(self):
		own = desk_call(preview_statement, company=ALLOWED_CO, customer=ALLOWED_CUSTOMER)
		self.assertIn(ALLOWED_INVOICE, _blob(own))
		self.assertNotIn(CROSS_INVOICE, _blob(own))

		try:
			preview = desk_call(preview_statement, company=HIDDEN_CO, customer=ALLOWED_CUSTOMER)
		except frappe.PermissionError:
			preview = None
		if preview is not None:
			self.assertNotIn(CROSS_INVOICE, _blob(preview))
			self.assertNotIn(CROSS_REASON, _blob(preview))

	def test_statement_email_is_not_sent_for_another_company(self):
		sent_before = len(frappe.outbox)
		try:
			desk_call(
				send_statement,
				company=HIDDEN_CO,
				customer=ALLOWED_CUSTOMER,
				recipient=LEAK_RECIPIENT,
				call_name="CALL-CROSS",
			)
		except frappe.PermissionError:
			pass
		self.assertEqual(frappe.outbox[sent_before:], [])
		self.assertEqual(frappe.db._store[("Hero Collection Call", "CALL-CROSS")]["statement_sent_to"], "")

	def test_call_writes_do_not_land_for_another_company(self):
		try:
			desk_call(
				save_call,
				company=HIDDEN_CO,
				customer=ALLOWED_CUSTOMER,
				call_datetime="2026-04-02 10:00:00",
				direction="Outbound",
				phone="09170000009",
				outcome="Reached",
				notes="unauthorized-write-note",
			)
		except frappe.PermissionError:
			pass
		self.assertEqual(_stored("Hero Collection Call", notes="unauthorized-write-note"), [])

	def test_report_writes_do_not_land_for_another_company(self):
		try:
			desk_call(
				create_report,
				company=HIDDEN_CO,
				customer=ALLOWED_CUSTOMER,
				report_type="Incident",
				summary="unauthorized-report-summary",
				call_name="CALL-CROSS",
			)
		except frappe.PermissionError:
			pass
		self.assertEqual(_stored("Hero Collection Report", summary="unauthorized-report-summary"), [])
		self.assertEqual(frappe.db._store[("Hero Collection Call", "CALL-CROSS")]["collection_report"], "")

		try:
			desk_call(
				create_report,
				company=HIDDEN_CO,
				customer=ALLOWED_CUSTOMER,
				report_type="Claim",
				summary="unauthorized-dispute-report",
				sales_invoice=CROSS_INVOICE,
				raise_dispute=1,
			)
		except (frappe.PermissionError, Exception):
			pass
		self.assertEqual(_stored("Hero Collection Report", summary="unauthorized-dispute-report"), [])
		self.assertEqual(_stored("Hero Dispute", reason="unauthorized-dispute-report"), [])

	def test_receipt_for_another_company_is_not_created(self):
		try:
			result = desk_call(
				record_payment,
				company=HIDDEN_CO,
				customer=ALLOWED_CUSTOMER,
				amount=888,
				invoices=[CROSS_INVOICE],
			)
		except frappe.PermissionError:
			result = None
		self.assertEqual(_stored("Payment Entry", company=HIDDEN_CO, party=ALLOWED_CUSTOMER), ["PE-CROSS"])
		if result is not None:
			self.assertNotIn(CROSS_INVOICE, _blob(result))


if __name__ == "__main__":
	unittest.main()
