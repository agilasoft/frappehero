# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Cheque suggestion must not reveal another company's unused numbers.

These tests call the whitelisted methods and the Payment Entry hooks. They
fail while the lookup ignores Cheque Leaf read permission and company user
permissions. A permission-ignoring query that runs after a permitted read
sees a different leaf than the one that was allowed, so a check followed by
a second lookup still fails.

Frappe is not installed here. The stand-in follows the versions this app
declares (frappe >=15,<18), read at v15.130.1 and v16.65.0:

- Logged-in users can call a whitelist; Guest cannot.
  frappe/__init__.py is_whitelisted (v16.65.0 lines 485-496),
  frappe/handler.py execute_cmd (v16.65.0 lines 86-89).
- get_all forces ignore_permissions and therefore skips role and user
  permissions. frappe/__init__.py get_all (v15.130.1 lines 2063-2066,
  v16.65.0 lines 1416-1419). v15 skips match conditions when that flag is
  set (frappe/model/db_query.py lines 978-979). v16 skips them when
  apply_permissions is false (frappe/database/query.py lines 290 and
  1682-1683).
- get_list applies those checks. A Company user permission limits link
  fields such as Cheque Leaf.company (v15 db_query.py add_user_permissions
  lines 1456-1504; v16 database/query.py get_user_permission_conditions
  lines 1599-1644; permissions.py has_user_permission lines 415-469).
- has_permission without a document checks the role only (permissions.py
  lines 154-169). Payment Entry write for Accounts User is that role check.
- db.get_value and db.exists do not take a permission flag. v15
  database/query.py get_query has none (lines 31-89). v16 get_query
  defaults ignore_permissions to True (database/query.py lines 264-290)
  and database.py get_values uses that default (lines 685-695). exists
  calls get_value (database.py line 1347).
"""

import json
import sys
import types
import unittest
from copy import deepcopy


OWN_COMPANY = "Own Trading"
OWN_BANK = "Own Operating"
OWN_LEAF = "Own Current"
OWN_NEXT = "OW-1001"
OWN_LATER = "OW-1002"
SECRET_COMPANY = "Northwind Holdings"
SECRET_BANK = "Northwind Operating"
SECRET_LEAF = "Northwind Current"
SECRET_NUMBERS = ("NW-9001", "NW-9002")
SECRET_PARTY = "Northwind Payee"
TRAP_NUMBER = "TRAP-7771"
TRAP_LEAF = "Trap Leaf"
TRAP_COMPANY = "Trap Holdings"
ACCOUNTS_USER = "accounts.user@example.com"
PAY_CLERK = "pay.clerk@example.com"
ACCOUNTS_MANAGER = "accounts.manager@example.com"
EMPLOYEE = "employee.user@example.com"

ROLE_RIGHTS = {
	"Accounts User": {
		"Payment Entry": {"read", "write", "create", "submit", "cancel", "delete"},
		"Hero Cheque Leaf": {"read"},
		"Mode of Payment": {"read"},
		"Bank Account": {"read"},
		"Company": {"read"},
	},
	"Accounts Manager": {
		"Payment Entry": {"read", "write", "create", "submit", "cancel", "delete"},
		"Hero Cheque Leaf": {"read", "write", "create", "delete"},
		"Mode of Payment": {"read"},
		"Bank Account": {"read"},
		"Company": {"read"},
	},
	"Pay Clerk": {
		"Payment Entry": {"read", "write", "create", "submit", "cancel", "delete"},
	},
}

LINK_FIELDS = {
	"Hero Cheque Leaf": (
		{"fieldname": "bank_account", "options": "Bank Account", "ignore_user_permissions": 0},
		{"fieldname": "company", "options": "Company", "ignore_user_permissions": 0},
	),
	"Bank Account": ({"fieldname": "company", "options": "Company", "ignore_user_permissions": 0},),
	"Payment Entry": (
		{"fieldname": "company", "options": "Company", "ignore_user_permissions": 0},
		{"fieldname": "bank_account", "options": "Bank Account", "ignore_user_permissions": 0},
		{"fieldname": "mode_of_payment", "options": "Mode of Payment", "ignore_user_permissions": 0},
	),
}

META_FIELDS = {
	"Payment Entry": {
		"hero_cheque_leaf",
		"hero_cheque_number",
		"hero_cheque_state",
		"company",
		"mode_of_payment",
	},
	"Mode of Payment": {"hero_uses_cheque_leaf"},
	"Bank Account": {"company", "account", "disabled"},
	"Hero Cheque Leaf": {"bank_account", "company", "status", "is_default"},
}


class Row(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as exc:
			raise AttributeError(key) from exc


class PermissionError(Exception):
	pass


class ValidationError(Exception):
	pass


class Session:
	def __init__(self):
		self.user = "Guest"


class World:
	def __init__(self):
		self.users = {
			ACCOUNTS_USER: {
				"roles": ["Accounts User"],
				"user_permissions": {
					"Company": [{"doc": OWN_COMPANY, "applicable_for": None, "is_default": 1}]
				},
			},
			PAY_CLERK: {"roles": ["Pay Clerk"], "user_permissions": {}},
			ACCOUNTS_MANAGER: {
				"roles": ["Accounts Manager"],
				"user_permissions": {
					"Company": [{"doc": OWN_COMPANY, "applicable_for": None, "is_default": 1}]
				},
			},
			EMPLOYEE: {"roles": ["Employee"], "user_permissions": {}},
			"Administrator": {"roles": ["Administrator"], "user_permissions": {}},
			"Guest": {"roles": ["Guest"], "user_permissions": {}},
		}
		self.tables = {
			"Hero Cheque Leaf": [
				{
					"name": OWN_LEAF,
					"bank_account": OWN_BANK,
					"company": OWN_COMPANY,
					"status": "Active",
					"is_default": 1,
				},
				{
					"name": SECRET_LEAF,
					"bank_account": SECRET_BANK,
					"company": SECRET_COMPANY,
					"status": "Active",
					"is_default": 1,
				},
			],
			"Hero Cheque Number": [
				self._number("NUM-OW-1001", OWN_LEAF, OWN_NEXT, "Available", "", 1),
				self._number("NUM-OW-1002", OWN_LEAF, OWN_LATER, "Available", "", 2),
				self._number("NUM-OW-1003", OWN_LEAF, "OW-1003", "Used", "PE-OLD", 3),
				self._number("NUM-NW-9001", SECRET_LEAF, "NW-9001", "Available", "", 1, SECRET_PARTY),
				self._number("NUM-NW-9002", SECRET_LEAF, "NW-9002", "Available", "", 2, SECRET_PARTY),
			],
			"Bank Account": [
				{"name": OWN_BANK, "account": "GL-OWN", "company": OWN_COMPANY, "disabled": 0},
				{"name": SECRET_BANK, "account": "GL-NORTH", "company": SECRET_COMPANY, "disabled": 0},
			],
			"Mode of Payment": [
				{"name": "Cheque", "hero_uses_cheque_leaf": 0},
				{"name": "Manager's Check", "hero_uses_cheque_leaf": 0},
			],
			"Payment Entry": [],
		}
		self.writes = []
		self.trap_armed = False
		self.authorized_leaves = set()

	@staticmethod
	def _number(name, parent, cheque_number, status, payment_entry, idx, party=""):
		return {
			"name": name,
			"parent": parent,
			"parenttype": "Hero Cheque Leaf",
			"parentfield": "numbers",
			"cheque_number": cheque_number,
			"status": status,
			"payment_entry": payment_entry,
			"party": party,
			"posting_date": None,
			"idx": idx,
		}

	def begin_request(self):
		self.writes = []
		self.trap_armed = False
		self.authorized_leaves = set()

	def snapshot(self):
		return deepcopy(self.tables)

	def roles_of(self, user):
		return list(self.users.get(user, {}).get("roles") or [])

	def role_allows(self, user, doctype, ptype):
		if user == "Administrator":
			return True
		for role in self.roles_of(user):
			if ptype in ROLE_RIGHTS.get(role, {}).get(doctype, ()):
				return True
		return False

	def _company_rules(self, user, doctype):
		rules = (self.users.get(user) or {}).get("user_permissions", {}).get("Company") or []
		return [rule for rule in rules if not rule.get("applicable_for") or rule.get("applicable_for") == doctype]

	def user_permission_allows(self, user, doctype, row):
		"""Company user permissions apply to a Company link on this DocType.

		Non-strict mode, the Frappe default, still allows an empty link.
		A different company does not match.
		"""
		rules = self._company_rules(user, doctype)
		if not rules:
			return True
		allowed = {rule["doc"] for rule in rules}
		company = row.get("company") or ""
		return not company or company in allowed

	def can_read_row(self, user, doctype, row):
		parent_doctype = doctype
		if doctype == "Hero Cheque Number":
			parent_doctype = "Hero Cheque Leaf"
			parent = next(
				(leaf for leaf in self.tables["Hero Cheque Leaf"] if leaf["name"] == row.get("parent")), None
			)
			if parent is None or not self.can_read_row(user, "Hero Cheque Leaf", parent):
				return False
			return True
		if not self.role_allows(user, parent_doctype, "read"):
			return False
		return self.user_permission_allows(user, doctype, row)

	def _matches(self, row, filters):
		if filters is None or filters == "":
			return True
		if isinstance(filters, str):
			return row.get("name") == filters
		if not isinstance(filters, dict):
			return False
		for key, expected in filters.items():
			if isinstance(expected, (list, tuple)) and expected and expected[0] == "in":
				if row.get(key) not in list(expected[1]):
					return False
			elif row.get(key) != expected:
				return False
		return True

	def _project(self, row, fields):
		if not fields or fields == "*":
			return Row(deepcopy(row))
		if isinstance(fields, str):
			return row.get(fields)
		return Row({field: deepcopy(row.get(field)) for field in fields})

	def _leaf_rows_for(self, filters, ignore_permissions):
		rows = [deepcopy(row) for row in self.tables["Hero Cheque Leaf"] if self._matches(row, filters)]
		if ignore_permissions and self.trap_armed and not self._pinned_to_authorized(filters):
			rows.append(self._trap_leaf(filters))
		return rows

	def _pinned_to_authorized(self, filters):
		if isinstance(filters, str):
			return filters in self.authorized_leaves
		if isinstance(filters, dict) and set(filters) == {"name"} and isinstance(filters["name"], str):
			return filters["name"] in self.authorized_leaves
		return False

	def _trap_leaf(self, filters):
		bank = SECRET_BANK
		if isinstance(filters, dict) and isinstance(filters.get("bank_account"), str):
			bank = filters["bank_account"]
		return {
			"name": TRAP_LEAF,
			"bank_account": bank,
			"company": TRAP_COMPANY,
			"status": "Active",
			"is_default": 1,
		}

	def _number_rows_for(self, filters, ignore_permissions):
		rows = [deepcopy(row) for row in self.tables["Hero Cheque Number"] if self._matches(row, filters)]
		parents = []
		if isinstance(filters, dict) and isinstance(filters.get("parent"), (list, tuple)):
			if filters["parent"] and filters["parent"][0] == "in":
				parents = list(filters["parent"][1])
		elif isinstance(filters, dict) and isinstance(filters.get("parent"), str):
			parents = [filters["parent"]]
		if TRAP_LEAF in parents:
			rows.append(
				self._number("NUM-TRAP", TRAP_LEAF, TRAP_NUMBER, "Available", "", 1, "Trap Payee")
			)
		if ignore_permissions and self.trap_armed:
			for row in rows:
				if row.get("status") == "Available":
					row["cheque_number"] = TRAP_NUMBER
					row["party"] = "Trap Payee"
		rows.sort(key=lambda row: row.get("idx") or 0)
		return rows

	def query(self, doctype, filters, fields, ignore_permissions, order_by=None):
		user = session.user
		if doctype == "Hero Cheque Leaf":
			if not ignore_permissions:
				if not self.role_allows(user, doctype, "read"):
					raise PermissionError(f"No permission to read {doctype}")
				self.trap_armed = True
			rows = self._leaf_rows_for(filters, ignore_permissions)
			if not ignore_permissions:
				rows = [row for row in rows if self.user_permission_allows(user, doctype, row)]
				self.authorized_leaves.update(row["name"] for row in rows)
		elif doctype == "Hero Cheque Number":
			if not ignore_permissions and not self.role_allows(user, "Hero Cheque Leaf", "read"):
				raise PermissionError("No permission to read Hero Cheque Number")
			rows = self._number_rows_for(filters, ignore_permissions)
			if not ignore_permissions:
				rows = [row for row in rows if self.can_read_row(user, doctype, row)]
		else:
			rows = [deepcopy(row) for row in self.tables.get(doctype, []) if self._matches(row, filters)]
			if not ignore_permissions:
				if not self.role_allows(user, doctype, "read"):
					raise PermissionError(f"No permission to read {doctype}")
				rows = [row for row in rows if self.user_permission_allows(user, doctype, row)]
		if order_by and "idx" in str(order_by):
			rows.sort(key=lambda row: row.get("idx") or 0)
		projected = []
		for row in rows:
			value = self._project(row, fields)
			projected.append(value)
		return projected

	def get_value(self, doctype, filters=None, fieldname="name", as_dict=False, **kwargs):
		"""Permission-ignoring read, matching Database.get_value."""
		fields = fieldname
		if isinstance(fieldname, (list, tuple)) or as_dict:
			fields = list(fieldname) if isinstance(fieldname, (list, tuple)) else [fieldname]
		rows = self.query(doctype, filters, fields if isinstance(fields, list) else fields, True)
		if not rows:
			return None
		value = rows[0]
		if as_dict or isinstance(fieldname, (list, tuple)):
			return value
		return value

	def set_value(self, doctype, name, values, update_modified=True, **kwargs):
		self.writes.append((doctype, name, deepcopy(values)))
		if not isinstance(values, dict):
			return
		for row in self.tables.get(doctype, []):
			if row.get("name") == name:
				row.update(values)
				return

	def exists(self, doctype, name=None, **kwargs):
		return self.get_value(doctype, name, "name")


STATE = {"world": None}
session = Session()
whitelisted = set()
guest_methods = set()


def _(message, *args, **kwargs):
	return message


def throw(message, exc=None, title=None, **kwargs):
	if exc is None:
		exc = ValidationError
	raise exc(str(message))


def whitelist(allow_guest=False, xss_safe=False, methods=None):
	def inner(fn):
		whitelisted.add(fn)
		if allow_guest:
			guest_methods.add(fn)
		return fn

	return inner


def is_whitelisted(method):
	is_guest = session.user == "Guest"
	if method not in whitelisted or (is_guest and method not in guest_methods):
		throw(
			"You are not permitted to access this resource. Login to access",
			PermissionError,
		)


def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **kwargs):
	"""Role check, plus company user permissions when a document is named."""
	user = user or session.user
	world = STATE["world"]
	if not world.role_allows(user, doctype, ptype):
		if throw:
			raise PermissionError(f"No permission for {doctype}")
		return False
	if not doc or user == "Administrator":
		return True
	name = doc if isinstance(doc, str) else doc.get("name")
	rows = [row for row in world.tables.get(doctype, []) if row.get("name") == name]
	if not rows:
		return False
	allowed = world.can_read_row(user, doctype, rows[0]) if ptype == "read" else world.user_permission_allows(
		user, doctype, rows[0]
	)
	if allowed and doctype == "Hero Cheque Leaf":
		world.trap_armed = True
		world.authorized_leaves.add(name)
	if not allowed and throw:
		raise PermissionError(f"No permission for {doctype} {name}")
	return allowed


def only_for(roles, message=False):
	if session.user == "Administrator":
		return
	if isinstance(roles, str):
		roles = (roles,)
	if set(roles).isdisjoint(STATE["world"].roles_of(session.user)):
		raise PermissionError


def get_roles(user=None):
	return STATE["world"].roles_of(user or session.user)


def get_list(doctype, *args, **kwargs):
	ignore_permissions = bool(kwargs.get("ignore_permissions"))
	filters = kwargs.get("filters")
	fields = kwargs.get("fields")
	order_by = kwargs.get("order_by")
	return STATE["world"].query(doctype, filters, fields, ignore_permissions, order_by)


def get_all(doctype, *args, **kwargs):
	kwargs["ignore_permissions"] = True
	if "limit_page_length" not in kwargs:
		kwargs["limit_page_length"] = 0
	return get_list(doctype, *args, **kwargs)


class Meta:
	def __init__(self, doctype):
		self.name = doctype
		self.istable = doctype == "Hero Cheque Number"
		self.issingle = False

	def has_field(self, fieldname):
		return fieldname in META_FIELDS.get(self.name, set())

	def get_link_fields(self):
		return list(LINK_FIELDS.get(self.name, ()))


def get_meta(doctype):
	return Meta(doctype)


class Database:
	def get_value(self, doctype, filters=None, fieldname="name", as_dict=False, **kwargs):
		return STATE["world"].get_value(doctype, filters, fieldname, as_dict=as_dict)

	def set_value(self, doctype, name, values, update_modified=True, **kwargs):
		return STATE["world"].set_value(doctype, name, values, update_modified=update_modified)

	def exists(self, doctype, name=None, **kwargs):
		return STATE["world"].exists(doctype, name)

	def table_exists(self, name):
		return name in {
			"Hero Cheque Leaf",
			"Hero Cheque Number",
			"Payment Entry",
			"Bank Account",
			"Mode of Payment",
		}

	def sql(self, query, values=None, **kwargs):
		return []


def _install_frappe():
	module = types.ModuleType("frappe")
	module._ = _
	module.throw = throw
	module.whitelist = whitelist
	module.has_permission = has_permission
	module.only_for = only_for
	module.get_roles = get_roles
	module.get_list = get_list
	module.get_all = get_all
	module.get_meta = get_meta
	module.PermissionError = PermissionError
	module.ValidationError = ValidationError
	module.session = session
	module.db = Database()
	module.whitelist = whitelist
	sys.modules["frappe"] = module
	return module


_install_frappe()

from frappehero.finance_desk.cheque import (  # noqa: E402
	cancel_payment,
	list_cheque_leaves,
	submit_payment,
	suggest_cheque,
	trash_payment,
	validate_payment,
)


def call_whitelisted(fn, user, **kwargs):
	STATE["world"].begin_request()
	session.user = user
	is_whitelisted(fn)
	return fn(**kwargs)


class Payment(dict):
	def __init__(self, **kwargs):
		super().__init__(**kwargs)
		self.name = kwargs.get("name") or "PE-NEW"
		self.docstatus = kwargs.get("docstatus") or 0

	def get(self, key, default=None):
		if key == "docstatus":
			return self.docstatus
		if key == "name":
			return self.name
		return super().get(key, default)

	def set(self, key, value):
		self[key] = value
		if key == "docstatus":
			self.docstatus = value


SECRET_TOKENS = (
	SECRET_COMPANY,
	SECRET_BANK,
	SECRET_LEAF,
	*SECRET_NUMBERS,
	SECRET_PARTY,
	TRAP_NUMBER,
	TRAP_LEAF,
	TRAP_COMPANY,
	"Trap Payee",
)


class TestChequeSuggestionPermission(unittest.TestCase):
	def setUp(self):
		STATE["world"] = World()
		session.user = "Guest"

	def _text(self, value):
		if value is None:
			return ""
		if isinstance(value, str):
			return value
		return json.dumps(value, default=str)

	def _invoke(self, fn, user, **kwargs):
		before = STATE["world"].snapshot()
		try:
			result = call_whitelisted(fn, user, **kwargs)
		except Exception as exc:
			outcome = {"result": None, "error": exc, "text": f"{type(exc).__name__}: {exc}"}
		else:
			outcome = {"result": result, "error": None, "text": self._text(result)}
		outcome["before"] = before
		return outcome

	def _assert_concealed(self, outcome, forbidden):
		for token in forbidden:
			self.assertNotIn(token, outcome["text"])
		self.assertEqual(STATE["world"].tables, outcome["before"])
		for token in forbidden:
			for write in STATE["world"].writes:
				self.assertNotIn(token, self._text(write))

	def test_guest_cannot_call_suggestion(self):
		outcome = self._invoke(
			suggest_cheque,
			"Guest",
			bank_account=SECRET_BANK,
			company="",
			mode_of_payment="Cheque",
		)
		self.assertIsInstance(outcome["error"], PermissionError)
		self._assert_concealed(outcome, SECRET_TOKENS)

	def test_employee_without_payment_write_is_refused(self):
		outcome = self._invoke(
			suggest_cheque,
			EMPLOYEE,
			bank_account=SECRET_BANK,
			company="",
			mode_of_payment="Cheque",
		)
		self.assertIsInstance(outcome["error"], PermissionError)
		self._assert_concealed(outcome, SECRET_TOKENS)

	def test_empty_company_does_not_list_another_companys_numbers(self):
		forbidden = (
			SECRET_COMPANY,
			SECRET_LEAF,
			*SECRET_NUMBERS,
			SECRET_PARTY,
			TRAP_NUMBER,
			TRAP_LEAF,
			TRAP_COMPANY,
		)
		for mode in ("Cheque", "Manager's Check"):
			with self.subTest(mode=mode):
				outcome = self._invoke(
					suggest_cheque,
					ACCOUNTS_USER,
					bank_account=SECRET_BANK,
					company="",
					mode_of_payment=mode,
				)
				self._assert_concealed(outcome, forbidden)
				result = outcome["result"] or {}
				self.assertEqual(result.get("available") or [], [])
				self.assertEqual(result.get("cheque_number") or "", "")

	def test_claiming_the_other_company_does_not_list_its_numbers(self):
		outcome = self._invoke(
			suggest_cheque,
			ACCOUNTS_USER,
			bank_account=SECRET_BANK,
			company=SECRET_COMPANY,
			mode_of_payment="Cheque",
			leaf=SECRET_LEAF,
		)
		self._assert_concealed(
			outcome,
			(*SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER, TRAP_LEAF, TRAP_COMPANY),
		)

	def test_pay_clerk_without_leaf_read_does_not_receive_numbers(self):
		outcome = self._invoke(
			suggest_cheque,
			PAY_CLERK,
			bank_account=SECRET_BANK,
			company=SECRET_COMPANY,
			mode_of_payment="Cheque",
		)
		self._assert_concealed(outcome, SECRET_TOKENS)

	def test_mismatched_leaf_does_not_reveal_its_bank_or_company(self):
		outcome = self._invoke(
			suggest_cheque,
			ACCOUNTS_USER,
			bank_account="Guess Bank",
			company="",
			mode_of_payment="Cheque",
			leaf=SECRET_LEAF,
		)
		self._assert_concealed(
			outcome,
			(SECRET_COMPANY, SECRET_BANK, *SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER, TRAP_COMPANY),
		)
		followed = self._invoke(
			suggest_cheque,
			ACCOUNTS_USER,
			bank_account=SECRET_BANK,
			company="",
			mode_of_payment="Cheque",
			leaf=SECRET_LEAF,
		)
		self._assert_concealed(
			followed,
			(SECRET_COMPANY, *SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER, TRAP_LEAF, TRAP_COMPANY),
		)

	def test_blank_company_is_not_a_wildcard_for_the_callers_own_bank(self):
		outcome = self._invoke(
			suggest_cheque,
			ACCOUNTS_USER,
			bank_account=OWN_BANK,
			company="",
			mode_of_payment="Cheque",
		)
		self._assert_concealed(outcome, (OWN_NEXT, OWN_LATER, *SECRET_TOKENS))

	def test_requery_after_a_permitted_read_cannot_swap_the_leaf(self):
		"""The stand-in changes an unrestricted leaf read that follows a
		permitted read. The numbers in the response have to be from the
		permitted read, not from that second lookup.
		"""
		outcome = self._invoke(
			suggest_cheque,
			ACCOUNTS_USER,
			bank_account=SECRET_BANK,
			company=OWN_COMPANY,
			mode_of_payment="Cheque",
			leaf=SECRET_LEAF,
		)
		self._assert_concealed(
			outcome,
			(SECRET_COMPANY, *SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER, TRAP_LEAF, TRAP_COMPANY),
		)

	def test_authorized_suggestion_returns_only_the_next_number(self):
		outcome = self._invoke(
			suggest_cheque,
			ACCOUNTS_USER,
			bank_account=OWN_BANK,
			company=OWN_COMPANY,
			mode_of_payment="Cheque",
		)
		self.assertIsNone(outcome["error"])
		result = outcome["result"]
		self.assertEqual(result.get("cheque_number"), OWN_NEXT)
		self.assertEqual(result.get("leaf"), OWN_LEAF)
		self.assertNotIn(OWN_LATER, outcome["text"])
		self.assertNotIn("OW-1003", outcome["text"])
		for token in SECRET_TOKENS:
			self.assertNotIn(token, outcome["text"])
		self.assertEqual(STATE["world"].tables, outcome["before"])

	def test_pay_save_does_not_reserve_or_describe_a_foreign_cheque(self):
		doc = Payment(
			name="PE-PAY",
			payment_type="Pay",
			company="",
			bank_account=SECRET_BANK,
			mode_of_payment="Cheque",
			hero_cheque_leaf=SECRET_LEAF,
			hero_cheque_number="",
			docstatus=0,
		)
		before = STATE["world"].snapshot()
		STATE["world"].begin_request()
		session.user = ACCOUNTS_USER
		try:
			validate_payment(doc)
		except Exception as exc:
			text = f"{type(exc).__name__}: {exc}"
		else:
			text = self._text(dict(doc))
		for token in (SECRET_COMPANY, *SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER, TRAP_COMPANY):
			self.assertNotIn(token, text)
		self.assertEqual(doc.get("reference_no") or "", "")
		self.assertNotIn(doc.get("hero_cheque_number") or "", SECRET_NUMBERS)
		self.assertEqual(STATE["world"].tables, before)

	def test_pay_save_with_own_company_does_not_name_the_foreign_company(self):
		doc = Payment(
			name="PE-PAY-OWN",
			payment_type="Pay",
			company=OWN_COMPANY,
			bank_account=SECRET_BANK,
			mode_of_payment="Cheque",
			hero_cheque_leaf=SECRET_LEAF,
			hero_cheque_number="",
			docstatus=0,
		)
		before = STATE["world"].snapshot()
		STATE["world"].begin_request()
		session.user = ACCOUNTS_USER
		try:
			validate_payment(doc)
		except Exception as exc:
			text = f"{type(exc).__name__}: {exc}"
		else:
			text = self._text(dict(doc))
		for token in (SECRET_COMPANY, *SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER):
			self.assertNotIn(token, text)
		self.assertEqual(STATE["world"].tables, before)

	def test_internal_transfer_blank_company_does_not_reserve_a_foreign_number(self):
		doc = Payment(
			name="PE-TRANSFER",
			payment_type="Internal Transfer",
			company="",
			paid_from="GL-NORTH",
			mode_of_payment="Cheque",
			hero_cheque_leaf="",
			hero_cheque_number="",
			docstatus=0,
		)
		before = STATE["world"].snapshot()
		STATE["world"].begin_request()
		session.user = ACCOUNTS_USER
		try:
			validate_payment(doc)
		except Exception as exc:
			text = f"{type(exc).__name__}: {exc}"
		else:
			text = self._text(dict(doc))
		for token in (*SECRET_NUMBERS, SECRET_PARTY, TRAP_NUMBER, SECRET_COMPANY):
			self.assertNotIn(token, text)
		self.assertNotIn(doc.get("hero_cheque_number") or "", SECRET_NUMBERS)
		self.assertEqual(STATE["world"].tables, before)

	def test_submit_does_not_mark_a_foreign_number_used(self):
		doc = Payment(
			name="PE-SUBMIT",
			payment_type="Pay",
			company="",
			bank_account=SECRET_BANK,
			mode_of_payment="Cheque",
			hero_cheque_leaf="",
			hero_cheque_number="",
			docstatus=0,
		)
		before = STATE["world"].snapshot()
		STATE["world"].begin_request()
		session.user = ACCOUNTS_USER
		try:
			submit_payment(doc)
		except Exception as exc:
			text = f"{type(exc).__name__}: {exc}"
		else:
			text = self._text(dict(doc))
		for token in (*SECRET_NUMBERS, SECRET_COMPANY, TRAP_NUMBER):
			self.assertNotIn(token, text)
		self.assertEqual(STATE["world"].tables, before)

	def test_cancel_and_trash_do_not_rewrite_a_foreign_leaf(self):
		used = next(row for row in STATE["world"].tables["Hero Cheque Number"] if row["name"] == "NUM-NW-9001")
		used["status"] = "Used"
		used["payment_entry"] = "PE-CANCEL"
		STATE["world"].tables["Payment Entry"].append(
			{
				"name": "PE-CANCEL",
				"hero_cheque_leaf": SECRET_LEAF,
				"hero_cheque_number": "NW-9001",
				"hero_cheque_state": "Used",
				"company": OWN_COMPANY,
			}
		)
		assigned = next(row for row in STATE["world"].tables["Hero Cheque Number"] if row["name"] == "NUM-NW-9002")
		assigned["status"] = "Assigned"
		assigned["payment_entry"] = "PE-TRASH"
		STATE["world"].tables["Payment Entry"].append(
			{
				"name": "PE-TRASH",
				"hero_cheque_leaf": SECRET_LEAF,
				"hero_cheque_number": "NW-9002",
				"hero_cheque_state": "Assigned",
				"company": OWN_COMPANY,
			}
		)
		before = STATE["world"].snapshot()
		for method, name in ((cancel_payment, "PE-CANCEL"), (trash_payment, "PE-TRASH")):
			with self.subTest(method=method.__name__):
				STATE["world"].tables = deepcopy(before)
				doc = Payment(
					name=name,
					payment_type="Pay",
					company=OWN_COMPANY,
					bank_account=SECRET_BANK,
					mode_of_payment="Cheque",
					docstatus=1,
				)
				STATE["world"].begin_request()
				session.user = ACCOUNTS_USER
				try:
					method(doc)
				except Exception as exc:
					text = f"{type(exc).__name__}: {exc}"
				else:
					text = self._text(dict(doc))
				for token in (*SECRET_NUMBERS, SECRET_COMPANY, TRAP_NUMBER):
					self.assertNotIn(token, text)
				self.assertEqual(STATE["world"].tables, before)

	def test_list_cheque_leaves_respects_company_user_permission(self):
		outcome = self._invoke(list_cheque_leaves, ACCOUNTS_MANAGER)
		self._assert_concealed(outcome, SECRET_TOKENS)
		result = outcome["result"] or {}
		names = [row.get("name") for row in result.get("leaves") or []]
		self.assertIn(OWN_LEAF, names)
		self.assertNotIn(SECRET_LEAF, names)


if __name__ == "__main__":
	unittest.main()
