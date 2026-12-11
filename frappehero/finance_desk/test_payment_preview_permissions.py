# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Invoice fields must stay out of a payment preview the caller cannot read.

These tests fail while preview, the Payment Entry hook, and outstanding-invoice
loading copy a receivable or payable account, or an outstanding amount, from an
invoice the caller is not allowed to read. They pass once that row is omitted.
"""

import importlib
import inspect
import json
import sys
import types
import unittest

SECRET_RECEIVABLE = "Receivable Account Hidden From Caller"
OPEN_RECEIVABLE = "Receivable Account The Caller May See"
SECRET_PAYABLE = "Payable Account Hidden From Caller"
OPEN_PAYABLE = "Payable Account The Caller May See"
SECRET_OUTSTANDING = 41807.33
OPEN_OUTSTANDING = 12.5
SECRET_SALES = "SINV-SECRET"
OPEN_SALES = "SINV-OPEN"
SECRET_PURCHASE = "PINV-SECRET"
OPEN_PURCHASE = "PINV-OPEN"
HIDDEN_PARTY = "Hidden Party"
SHARED_PARTY = "Shared Party"
OTHER_PARTY = "Someone Else"
COMPANY = "ASL"
BANK = "Cash PHP"
CLERK = "payment-clerk@example.com"

PREVIEW = "frappehero.finance_desk.multi_currency_payment.preview"
OUTSTANDING = "frappehero.finance_desk.multi_currency_payment.outstanding_invoices"


class AlternateName:
	"""First string is the invoice the caller may read. Later strings are not.

	``_fill_missing_accounts`` reads the reference name once to see that it is
	present and again for the database lookup. A check on one lookup and a read
	of the next must not return the hidden account.
	"""

	def __init__(self):
		self.calls = 0

	def __str__(self):
		self.calls += 1
		if self.calls == 1:
			return OPEN_SALES
		return SECRET_SALES


class TestInvoicePermissionOnPaymentPreview(unittest.TestCase):
	def setUp(self):
		self.world = _world()
		self.desk = _load_desk(self.world)

	def test_preview_omits_receivable_when_the_party_does_not_match(self):
		payload = _payment(
			"Receive",
			"Customer",
			OTHER_PARTY,
			[{"reference_doctype": "Sales Invoice", "reference_name": SECRET_SALES}],
		)
		result, error = self._call(PREVIEW, payment=payload)
		self._assert_hidden(result, error, SECRET_RECEIVABLE, SECRET_OUTSTANDING)
		self.assertEqual(self.world.mutations, [])

	def test_preview_omits_payable_when_the_party_does_not_match(self):
		payload = _payment(
			"Pay",
			"Supplier",
			OTHER_PARTY,
			[{"reference_doctype": "Purchase Invoice", "reference_name": SECRET_PURCHASE}],
		)
		result, error = self._call(PREVIEW, payment=payload)
		self._assert_hidden(result, error, SECRET_PAYABLE, SECRET_OUTSTANDING)
		self.assertEqual(self.world.mutations, [])

	def test_preview_json_payload_omits_the_receivable(self):
		payload = json.dumps(
			_payment(
				"Receive",
				"Customer",
				OTHER_PARTY,
				[{"reference_doctype": "Sales Invoice", "reference_name": SECRET_SALES}],
			)
		)
		result, error = self._call(PREVIEW, payment=payload, cmd=PREVIEW)
		self._assert_hidden(result, error, SECRET_RECEIVABLE, SECRET_OUTSTANDING)

	def test_preview_omits_outstanding_when_the_party_matches(self):
		for payment_type, party_type, invoice, account in (
			("Receive", "Customer", SECRET_SALES, SECRET_RECEIVABLE),
			("Pay", "Supplier", SECRET_PURCHASE, SECRET_PAYABLE),
		):
			with self.subTest(invoice=invoice):
				self.world = _world()
				self.desk = _load_desk(self.world)
				payload = _payment(
					payment_type,
					party_type,
					SHARED_PARTY,
					[_allocated(invoice, payment_type)],
					received=10,
				)
				result, error = self._call(PREVIEW, payment=payload)
				self._assert_hidden(result, error, account, SECRET_OUTSTANDING)
				self.assertEqual(self.world.mutations, [])

	def test_preview_returns_only_the_invoice_that_was_authorized(self):
		for payment_type, party_type, secret, open_name, secret_account, open_account in (
			("Receive", "Customer", SECRET_SALES, OPEN_SALES, SECRET_RECEIVABLE, OPEN_RECEIVABLE),
			("Pay", "Supplier", SECRET_PURCHASE, OPEN_PURCHASE, SECRET_PAYABLE, OPEN_PAYABLE),
		):
			with self.subTest(invoice=secret):
				self.world = _world()
				self.desk = _load_desk(self.world)
				doctype = "Sales Invoice" if party_type == "Customer" else "Purchase Invoice"
				payload = _payment(
					payment_type,
					party_type,
					SHARED_PARTY,
					[
						_allocated(open_name, payment_type, doctype=doctype),
						_allocated(secret, payment_type, doctype=doctype),
					],
					received=20,
				)
				result, error = self._call(PREVIEW, payment=payload)
				self._assert_hidden(result, error, secret_account, SECRET_OUTSTANDING)
				self.assertIsNone(error)
				text = _text(result)
				self.assertIn(open_account, text)
				self.assertIn(str(OPEN_OUTSTANDING), text)

	def test_a_later_lookup_of_the_same_row_does_not_reveal_the_other_invoice(self):
		payload = _payment(
			"Receive",
			"Customer",
			OTHER_PARTY,
			[{"reference_doctype": "Sales Invoice", "reference_name": AlternateName()}],
		)
		result, error = self._call(PREVIEW, payment=payload)
		self._assert_hidden(result, error, SECRET_RECEIVABLE, SECRET_OUTSTANDING)

	def test_outstanding_invoices_omits_invoices_the_caller_cannot_read(self):
		for party_type, payment_type, secret_account in (
			("Customer", "Receive", SECRET_RECEIVABLE),
			("Supplier", "Pay", SECRET_PAYABLE),
		):
			with self.subTest(party_type=party_type):
				self.world = _world()
				self.desk = _load_desk(self.world)
				result, error = self._call(
					OUTSTANDING,
					company=COMPANY,
					party_type=party_type,
					party=SHARED_PARTY,
					posting_date="2026-06-01",
					payment_type=payment_type,
					bank_account=BANK,
					cmd=OUTSTANDING,
				)
				self._assert_hidden(result, error, secret_account, SECRET_OUTSTANDING)
				self.assertIsNone(error)
				text = _text(result)
				open_account = OPEN_RECEIVABLE if party_type == "Customer" else OPEN_PAYABLE
				self.assertIn(open_account, text)
				self.assertIn(str(OPEN_OUTSTANDING), text)
				self.assertEqual(self.world.mutations, [])

	def test_payment_entry_hook_omits_an_invoice_the_caller_cannot_read(self):
		for payment_type, party_type, invoice, account in (
			("Receive", "Customer", SECRET_SALES, SECRET_RECEIVABLE),
			("Pay", "Supplier", SECRET_PURCHASE, SECRET_PAYABLE),
		):
			with self.subTest(invoice=invoice):
				self.world = _world()
				self.desk = _load_desk(self.world)
				self.world.session.user = CLERK
				doc = self.desk.frappe.get_doc(
					_payment(
						payment_type,
						party_type,
						SHARED_PARTY,
						[_allocated(invoice, payment_type)],
						received=10,
					)
				)
				error = None
				try:
					self.desk.apply_to_payment(doc)
				except Exception as exc:
					error = exc
				self._assert_hidden(_snapshot(doc), error, account, SECRET_OUTSTANDING)
				self.assertEqual(self.world.mutations, [])

	def test_a_readable_invoice_is_still_previewed(self):
		payload = _payment(
			"Receive",
			"Customer",
			SHARED_PARTY,
			[_allocated(OPEN_SALES, "Receive")],
			received=10,
		)
		result, error = self._call(PREVIEW, payment=payload)
		self.assertIsNone(error)
		text = _text(result)
		self.assertIn(OPEN_RECEIVABLE, text)
		self.assertIn(str(OPEN_OUTSTANDING), text)
		self.assertNotIn(SECRET_RECEIVABLE, text)
		self.assertNotIn(str(SECRET_OUTSTANDING), text)

	def test_payment_read_is_still_required(self):
		self.world.doctype_read["Payment Entry"] = False
		payload = _payment(
			"Receive",
			"Customer",
			HIDDEN_PARTY,
			[_allocated(SECRET_SALES, "Receive")],
			received=10,
		)
		result, error = self._call(PREVIEW, payment=payload)
		self.assertIsInstance(error, self.world.permission_error)
		self._assert_hidden(result, error, SECRET_RECEIVABLE, SECRET_OUTSTANDING)

	def test_guest_cannot_call_preview(self):
		payload = _payment(
			"Receive",
			"Customer",
			OTHER_PARTY,
			[{"reference_doctype": "Sales Invoice", "reference_name": SECRET_SALES}],
		)
		result, error = self._call(PREVIEW, user="Guest", payment=payload)
		self.assertIsInstance(error, self.world.permission_error)
		self._assert_hidden(result, error, SECRET_RECEIVABLE, SECRET_OUTSTANDING)

	def _call(self, method, user=CLERK, **kwargs):
		try:
			return _dispatch(self.world, method, user, kwargs), None
		except Exception as exc:
			return None, exc

	def _assert_hidden(self, result, error, account, outstanding):
		text = _text(result) + _text(error)
		self.assertNotIn(account, text)
		self.assertNotIn(str(outstanding), text)


def _payment(payment_type, party_type, party, references, received=None):
	payment = {
		"doctype": "Payment Entry",
		"payment_type": payment_type,
		"party_type": party_type,
		"party": party,
		"company": COMPANY,
		"posting_date": "2026-06-01",
		"paid_from": BANK,
		"paid_to": BANK,
		"references": references,
	}
	if received is not None:
		if payment_type == "Receive":
			payment["received_amount"] = received
		else:
			payment["paid_amount"] = received
	return payment


def _allocated(name, payment_type, doctype=None):
	if doctype is None:
		doctype = "Sales Invoice" if payment_type == "Receive" else "Purchase Invoice"
	return {
		"reference_doctype": doctype,
		"reference_name": name,
		"hero_allocated_invoice_amount": 10,
	}


def _text(value):
	if value is None:
		return ""
	if isinstance(value, BaseException):
		return f"{value}"
	try:
		return json.dumps(value, default=str)
	except TypeError:
		return str(value)


def _snapshot(doc):
	references = []
	for row in doc.get("references") or []:
		references.append(
			{
				"reference_name": row.get("reference_name"),
				"hero_account": row.get("hero_account"),
				"outstanding_amount": row.get("outstanding_amount"),
			}
		)
	return {"references": references}


def _dispatch(world, method, user, kwargs):
	"""Call a whitelisted method the way Frappe's HTTP handler does.

	``handler.execute_cmd`` resolves the dotted path, ``is_whitelisted`` rejects
	a guest unless the method was registered with ``allow_guest``, and
	``frappe.call`` drops ``cmd``, ``ignore_permissions``, and ``flags``.
	"""
	function = _resolve(method)
	guest = user == "Guest"
	if function not in world.whitelisted or (guest and function not in world.guest_methods):
		raise world.permission_error("Method not allowed")
	world.session.user = user
	signature = inspect.signature(function)
	accepted = set(signature.parameters)
	newargs = {}
	for key, value in kwargs.items():
		if key in accepted:
			newargs[key] = value
	newargs.pop("ignore_permissions", None)
	newargs.pop("flags", None)
	return function(**newargs)


def _resolve(method):
	module_name, _, name = method.rpartition(".")
	module = importlib.import_module(module_name)
	return getattr(module, name)


class _Row(dict):
	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError as exc:
			raise AttributeError(name) from exc


class _Child(dict):
	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError:
			return None

	def __setattr__(self, name, value):
		self[name] = value

	def as_dict(self):
		return dict(self)


class _Flags(dict):
	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError:
			return None

	def __setattr__(self, name, value):
		self[name] = value


class _Doc:
	def __init__(self, data):
		self.flags = _Flags()
		for key, value in data.items():
			if key == "references" and isinstance(value, list):
				value = [_Child(row) if isinstance(row, dict) else row for row in value]
			setattr(self, key, value)

	def __getattr__(self, name):
		return None

	def get(self, name, default=None):
		value = getattr(self, name, default)
		if value is None and default is not None:
			return default
		return value

	def set(self, key, value, as_value=False):
		if key in ("deductions", "taxes", "references") and not as_value:
			self.__dict__[key] = []
			if value:
				self.extend(key, value)
			return
		setattr(self, key, value)

	def append(self, key, value=None, position=-1):
		if value is None:
			value = {}
		table = self.__dict__.get(key)
		if table is None:
			table = []
			setattr(self, key, table)
		child = value if isinstance(value, _Child) else _Child(value)
		if position == -1:
			table.append(child)
		else:
			table.insert(position, child)
		return child

	def extend(self, key, value):
		for row in value:
			self.append(key, row)


class _Meta:
	def __init__(self, doctype):
		self.name = doctype
		self.issingle = False

	def has_field(self, fieldname):
		return True


class _Database:
	def __init__(self, world):
		self.world = world

	def get_value(self, doctype, filters=None, fieldname="name", as_dict=False, **kwargs):
		matched = self._match(doctype, filters)
		if not matched:
			return None
		row = matched[0]
		if fieldname == "*":
			return _Row(row)
		if isinstance(fieldname, (list, tuple)):
			data = _Row({field: row.get(field) for field in fieldname})
			if as_dict:
				return data
			return tuple(data[field] for field in fieldname)
		return row.get(fieldname)

	def get_all(self, doctype, filters=None, fields=None, order_by=None, **kwargs):
		rows = self._match(doctype, filters)
		if order_by:
			parts = [part.strip() for part in str(order_by).split(",") if part.strip()]
			for part in reversed(parts):
				field, _, direction = part.partition(" ")
				rows.sort(
					key=lambda row, field=field: (row.get(field) is None, str(row.get(field))),
					reverse=direction.lower() == "desc",
				)
		selected = []
		for row in rows:
			if fields:
				selected.append(_Row({field: row.get(field) for field in fields}))
			else:
				selected.append(_Row({"name": row.get("name")}))
		return selected

	def exists(self, dt, dn=None, cache=False):
		if isinstance(dt, dict):
			dn = dict(dt)
			dt = dn.pop("doctype")
		if dt != "DocType" and dt == dn:
			return dn
		return self.get_value(dt, dn, "name")

	def _match(self, doctype, filters):
		rows = [dict(row) for row in self.world.rows.get(doctype, [])]
		if filters is None:
			return rows[:1]
		if isinstance(filters, dict):
			return [row for row in rows if _filters_match(row, filters)]
		if isinstance(filters, (list, tuple)):
			return []
		key = str(filters)
		return [row for row in rows if row.get("name") == key]

	def __getattr__(self, name):
		def mutation(*args, **kwargs):
			self.world.mutations.append(name)
			raise RuntimeError(name)

		return mutation


def _filters_match(row, filters):
	for key, expected in filters.items():
		value = row.get(key)
		if isinstance(expected, (list, tuple)) and expected:
			operator, target = expected[0], expected[1]
			if operator == ">" and not (value is not None and value > target):
				return False
			if operator == "<" and not (value is not None and value < target):
				return False
			if operator == "in" and value not in target:
				return False
			if operator not in (">", "<", "in") and value != expected:
				return False
		elif value != expected:
			return False
	return True


class _World:
	def __init__(self):
		self.rows = {}
		self.mutations = []
		self.whitelisted = []
		self.guest_methods = []
		self.session = types.SimpleNamespace(user=CLERK)
		self.permission_error = type("PermissionError", (Exception,), {})
		self.doctype_read = {
			"Payment Entry": True,
			"Sales Invoice": True,
			"Purchase Invoice": True,
		}
		self.denied = {
			("Sales Invoice", SECRET_SALES),
			("Purchase Invoice", SECRET_PURCHASE),
		}


def _world():
	world = _World()
	_seed(world)
	return world


def _seed(world):
	def add(doctype, **fields):
		world.rows.setdefault(doctype, []).append(fields)

	for name in (
		"DocType",
		"Payment Entry",
		"Payment Entry Reference",
		"Account",
		"Company",
		"Sales Invoice",
		"Purchase Invoice",
	):
		add("DocType", name=name)
	add(
		"Company",
		name=COMPANY,
		default_currency="PHP",
		exchange_gain_loss_account="Exchange Gain Loss",
		cost_center="Main",
	)
	add("Account", **_account(BANK, "Bank"))
	add("Account", **_account(SECRET_RECEIVABLE, "Receivable"))
	add("Account", **_account(OPEN_RECEIVABLE, "Receivable"))
	add("Account", **_account(SECRET_PAYABLE, "Payable"))
	add("Account", **_account(OPEN_PAYABLE, "Payable"))
	add("Account", **_account("Exchange Gain Loss", "Expense"))
	world.rows["Sales Invoice"] = [
		_invoice(SECRET_SALES, "customer", "debit_to", SHARED_PARTY, SECRET_RECEIVABLE, SECRET_OUTSTANDING),
		_invoice(OPEN_SALES, "customer", "debit_to", SHARED_PARTY, OPEN_RECEIVABLE, OPEN_OUTSTANDING),
	]
	world.rows["Purchase Invoice"] = [
		_invoice(SECRET_PURCHASE, "supplier", "credit_to", SHARED_PARTY, SECRET_PAYABLE, SECRET_OUTSTANDING),
		_invoice(OPEN_PURCHASE, "supplier", "credit_to", SHARED_PARTY, OPEN_PAYABLE, OPEN_OUTSTANDING),
	]


def _account(name, account_type):
	return {
		"name": name,
		"company": COMPANY,
		"account_currency": "PHP",
		"is_group": 0,
		"account_type": account_type,
		"disabled": 0,
	}


def _invoice(name, party_field, account_field, party, account, outstanding):
	return {
		"name": name,
		"company": COMPANY,
		"docstatus": 1,
		"currency": "PHP",
		"conversion_rate": 1,
		"outstanding_amount": outstanding,
		party_field: party,
		account_field: account,
	}


def _load_desk(world):
	frappe = types.ModuleType("frappe")
	frappe.whitelist = _whitelist(world)
	frappe._ = lambda message, *args, **kwargs: message
	frappe.PermissionError = world.permission_error
	frappe.throw = _throw
	frappe.has_permission = _has_permission(world)
	frappe.get_doc = _get_doc
	frappe.get_meta = _Meta
	frappe.get_all = lambda *args, **kwargs: _Database(world).get_all(*args, **kwargs)
	frappe.db = _Database(world)
	frappe.session = world.session
	frappe._dict = _Row
	sys.modules["frappe"] = frappe
	sys.modules.pop("frappehero.finance_desk.multi_currency_payment", None)
	module = importlib.import_module("frappehero.finance_desk.multi_currency_payment")
	module = importlib.reload(module)
	module.frappe = frappe
	return module


def _whitelist(world):
	def whitelist(allow_guest=False, xss_safe=False, methods=None):
		def inner(fn):
			target = fn.__func__ if hasattr(fn, "__func__") else fn
			world.whitelisted.append(target)
			if allow_guest:
				world.guest_methods.append(target)
			return fn

		return inner

	return whitelist


def _throw(message, exc=None, **kwargs):
	if isinstance(exc, type) and issubclass(exc, BaseException):
		raise exc(message)
	raise RuntimeError(message)


def _has_permission(world):
	def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
		if user is None:
			user = world.session.user
		if user == "Administrator":
			allowed = True
		else:
			name = _document_name(doc)
			allowed = bool(world.doctype_read.get(doctype)) and ptype == "read"
			if name is not None and (doctype, name) in world.denied:
				allowed = False
		if throw and not allowed:
			raise world.permission_error(f"No permission for {doctype}")
		return allowed

	return has_permission


def _document_name(doc):
	if doc is None:
		return None
	if isinstance(doc, str):
		return doc
	if isinstance(doc, int):
		return str(doc)
	return getattr(doc, "name", None)


def _get_doc(*args, **kwargs):
	data = None
	if args and isinstance(args[0], dict):
		data = args[0]
	elif args and isinstance(args[0], str) and len(args) >= 2:
		doctype, name = args[0], args[1]
		database = sys.modules["frappe"].db
		loaded = database.get_value(doctype, str(name), "*", as_dict=True)
		if not loaded:
			raise RuntimeError(f"{doctype} {name} not found")
		data = dict(loaded)
		data["doctype"] = doctype
	elif kwargs:
		data = kwargs
	if data is None:
		raise ValueError("Illegal arguments")
	return _Doc(data)


if __name__ == "__main__":
	unittest.main()
