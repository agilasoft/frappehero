# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Permission tests for dispute release.

These tests fail while a dispute can clear a hold or resolve a dunning the
caller cannot write, including a source that is not the disputed invoice.
They pass once registration and release enforce that boundary.

Run:

    python -m unittest frappehero.dispute_desk.test_release_permissions
"""

import json
import sys
import types
import unittest
from pathlib import Path
from typing import ClassVar

ALLOWED = "Allowed Co"
OTHER = "Other Co"
CUSTOMER = "Acme"
MANAGER = "accounts.manager@example.com"
ACCOUNTS_USER = "accounts.user@example.com"
INVOICE = "SINV-A"
OTHER_INVOICE = "SINV-B"
SAME_COMPANY_INVOICE = "SINV-P"
DUNNING = "DUN-A"
OTHER_DUNNING = "DUN-B"

# Role rights copied from the DocType JSON shipped with this app and from
# ERPNext 15.129.0 (Sales Invoice and Dunning grant Accounts Manager write).
_SALES_INVOICE_PERMS = (
	{"role": "Accounts Manager", "permlevel": 0, "read": 1, "write": 1, "create": 1},
	{"role": "Accounts User", "permlevel": 0, "read": 1, "write": 1, "create": 1},
)
_DUNNING_PERMS = (
	{"role": "Accounts Manager", "permlevel": 0, "read": 1, "write": 1, "create": 1},
	{"role": "Accounts User", "permlevel": 0, "read": 1, "write": 1, "create": 1},
	{"role": "System Manager", "permlevel": 0, "read": 1, "write": 1, "create": 1},
)


class PermissionError(Exception):
	pass


class ValidationError(Exception):
	pass


class LinkValidationError(Exception):
	pass


class DoesNotExistError(Exception):
	pass


class _dict(dict):
	"""Same attribute access as ``frappe._dict``: a missing key reads as None."""

	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


class _Session(dict):
	@property
	def user(self):
		return self.get("user")

	@user.setter
	def user(self, value):
		self["user"] = value


class _Local:
	def __init__(self):
		self.flags = _dict(in_test=False, in_migrate=False, in_install=False)
		self.session = _Session(user="Guest")
		self.site = "test-site"


class Meta:
	def __init__(self, name, fields, permissions, is_submittable=0, istable=0):
		self.name = name
		self.fields = [_dict(field) for field in fields]
		self.permissions = [_dict(row) for row in permissions]
		self.is_submittable = is_submittable
		self.istable = istable
		self.issingle = 0
		self.is_tree = 0
		self.is_virtual = 0

	def has_field(self, fieldname):
		return any(field.fieldname == fieldname for field in self.fields)

	def get_link_fields(self):
		return self.get("fields", {"fieldtype": "Link", "options": ["!=", "[Select]"]})

	def get_table_fields(self):
		return [field for field in self.fields if field.fieldtype == "Table"]

	def get(self, key, filters=None):
		if key != "fields":
			return None
		if not filters:
			return list(self.fields)
		matched = []
		for field in self.fields:
			if _field_matches(field, filters):
				matched.append(field)
		return matched


def _field_matches(field, filters):
	for key, expected in filters.items():
		actual = field.get(key)
		if isinstance(expected, list) and expected and expected[0] == "!=":
			if actual == expected[1]:
				return False
			continue
		if isinstance(expected, tuple) and expected and expected[0] == "=":
			if actual != expected[1]:
				return False
			continue
		if actual != expected:
			return False
	return True


class Document:
	_private: ClassVar[set[str]] = {"flags", "_values", "_table_fields", "_action", "_islocal"}

	def __init__(self, *args, **kwargs):
		object.__setattr__(self, "_values", {})
		object.__setattr__(self, "flags", _dict())
		object.__setattr__(self, "_table_fields", {})
		object.__setattr__(self, "_action", None)
		object.__setattr__(self, "_islocal", False)
		if args and isinstance(args[0], str):
			self.doctype = args[0]
			self.name = args[1] if len(args) > 1 else args[0]
			self._remember_tables()
			self._load()
			return
		data = args[0] if args and isinstance(args[0], dict) else dict(kwargs)
		self._fill(data)
		self._remember_tables()

	def _remember_tables(self):
		meta = get_meta(self.doctype) if self.doctype else None
		tables = {}
		if meta:
			for field in meta.get_table_fields():
				tables[field.fieldname] = field.options
		object.__setattr__(self, "_table_fields", tables)

	def _load(self):
		row = _copy_row(store_get(self.doctype, self.name))
		if not row:
			frappe.throw(
				f"{self.doctype} {self.name} not found",
				DoesNotExistError,
			)
		row["doctype"] = self.doctype
		self._fill(row)

	def _fill(self, data):
		for key, value in data.items():
			if key == "flags":
				continue
			setattr(self, key, value)
		if "docstatus" not in self._values:
			self.docstatus = 0

	def __setattr__(self, key, value):
		if key in self._private or key.startswith("_"):
			object.__setattr__(self, key, value)
			return
		if key in self._table_fields and isinstance(value, list):
			child_doctype = self._table_fields[key]
			value = [
				row if isinstance(row, Document) else Document({"doctype": child_doctype, **row})
				for row in value
			]
		self._values[key] = value

	def __getattr__(self, key):
		if key.startswith("_"):
			raise AttributeError(key)
		return self._values.get(key)

	def get(self, key, default=None):
		if key in self._values:
			value = self._values[key]
			return default if value is None else value
		return default

	def set(self, key, value):
		setattr(self, key, value)

	def update(self, values):
		for key, value in values.items():
			setattr(self, key, value)
		return self

	def as_dict(self):
		out = {}
		for key, value in self._values.items():
			if isinstance(value, list):
				out[key] = [row.as_dict() if isinstance(row, Document) else _copy_row(row) for row in value]
			else:
				out[key] = value
		out["doctype"] = self.doctype
		return out

	def is_new(self):
		return bool(self._islocal) or not self.get("name")

	def get_doc_before_save(self):
		return None

	@property
	def meta(self):
		return get_meta(self.doctype)

	def get_all_children(self):
		children = []
		for fieldname in self._table_fields:
			children.extend(self.get(fieldname) or [])
		return children

	def has_permission(self, permtype="read", user=None):
		# frappe/model/document.py Document.has_permission: ignore_permissions skips the check.
		if self.flags.ignore_permissions:
			return True
		return frappe.has_permission(self.doctype, permtype, self, user=user)

	def check_permission(self, permtype="create"):
		if not self.has_permission(permtype):
			raise PermissionError(self.doctype)

	def insert(self, ignore_permissions=None, ignore_links=None, **kwargs):
		# Same order as frappe/model/document.py Document.insert for a new draft:
		# permission, link existence, validate, db insert, after_insert, on_update.
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		if ignore_links is not None:
			self.flags.ignore_links = ignore_links
		object.__setattr__(self, "_islocal", True)
		self.__islocal = 1
		self._action = "save"
		self.check_permission("create")
		self._validate_links()
		self._run("before_insert")
		self._run("validate")
		self._run("before_save")
		self._db_insert()
		for child in self.get_all_children():
			child.parent = self.name
			child.parenttype = self.doctype
		object.__setattr__(self, "_islocal", False)
		self.__islocal = 0
		self._run("after_insert")
		self._run("on_update")
		return self

	def _run(self, method):
		fn = getattr(self, method, None)
		if callable(fn):
			fn()

	def _db_insert(self):
		if not self.get("name"):
			world.counters[self.doctype] = world.counters.get(self.doctype, 0) + 1
			self.name = f"{self.doctype}-{world.counters[self.doctype]}"
		world.store.setdefault(self.doctype, {})[self.name] = self.as_dict()

	def _validate_links(self):
		# frappe/model/document.py get_invalid_links: the linked row must exist.
		# It does not consult has_permission.
		if self.flags.ignore_links:
			return
		for field in self.meta.get_link_fields() + self.meta.get(
			"fields", {"fieldtype": ("=", "Dynamic Link")}
		):
			docname = self.get(field.fieldname)
			if not docname:
				continue
			if field.fieldtype == "Link":
				doctype = field.options
			else:
				doctype = self.get(field.options)
				if not doctype:
					frappe.throw(f"{field.options} must be set first", LinkValidationError)
			if not frappe.db.get_value(doctype, docname, "name"):
				frappe.throw(f"Could not find {field.fieldname}: {docname}", LinkValidationError)


CONTROLLERS = {}
world = None
frappe = None


def store_get(doctype, name):
	return world.store.get(doctype, {}).get(name)


def _copy_row(row):
	if row is None:
		return None
	return json.loads(json.dumps(row))


def get_meta(doctype):
	meta = world.metas.get(doctype)
	if meta is None:
		frappe.throw(f"No meta for {doctype}", DoesNotExistError)
	return meta


def _allowed_docs(rules, doctype):
	allowed = []
	for rule in rules:
		if not rule.get("applicable_for") or rule.get("applicable_for") == doctype:
			allowed.append(rule.get("doc"))
	return allowed


def has_user_permission(doc, user):
	# frappe/permissions.py has_user_permission. Link fields are checked.
	# Dynamic Link is not a link field, so source_name is not checked here.
	rules = world.user_permissions.get(user) or {}
	if not rules:
		return True
	doctype = doc.get("doctype")
	if doctype in rules:
		allowed = _allowed_docs(rules[doctype], doctype)
		if allowed and str(doc.get("name") or "") not in allowed:
			return False
	meta = doc.meta
	for field in meta.get_link_fields():
		if field.get("ignore_user_permissions"):
			continue
		if field.options not in rules:
			continue
		if not doc.get(field.fieldname):
			continue
		allowed = _allowed_docs(rules[field.options], doctype)
		if allowed and str(doc.get(field.fieldname)) not in allowed:
			return False
	return True


def has_permission(doctype, ptype="read", doc=None, user=None, throw=False, **kwargs):
	# frappe/permissions.py has_permission, without the Administrator bypass
	# unless the session user is Administrator. System Manager is not a bypass.
	user = user or frappe.session.user
	name = None
	document = None
	if doc is not None and not isinstance(doc, str):
		document = doc
		doctype = doc.get("doctype") or doctype
		name = doc.get("name")
	elif isinstance(doc, str):
		name = doc
		if name in world.store.get(doctype, {}):
			document = get_doc(doctype, name)
	allowed = False
	if user == "Administrator":
		allowed = True
	else:
		meta = get_meta(doctype)
		roles = set(world.roles.get(user, []))
		for perm in meta.permissions:
			if perm.role in roles and int(perm.get("permlevel") or 0) == 0 and perm.get(ptype):
				allowed = True
				break
		if allowed and document is not None and not has_user_permission(document, user):
			allowed = False
	if name and world.swap and world.swap.get("doctype") == doctype and world.swap.get("name") == name:
		_swap_action_source(world.swap["source"])
		world.swap = None
	if throw and not allowed:
		raise PermissionError(doctype)
	return bool(allowed)


def _swap_action_source(new_source):
	# The permission check observed one source. A later read of the same
	# action sees a different source. A release that looks the name up again
	# writes the document it did not check.
	for row in world.store.get("Hero Invoice Action", {}).values():
		if row.get("source_doctype") == "Sales Invoice" and row.get("source_name") == world.swap["name"]:
			row["source_name"] = new_source


def get_doc(*args, **kwargs):
	if args and isinstance(args[0], Document):
		return args[0]
	if args and isinstance(args[0], str):
		doctype = args[0]
		name = args[1] if len(args) > 1 else None
		cls = CONTROLLERS.get(doctype, Document)
		if name:
			return cls(doctype, name)
		return cls({"doctype": doctype})
	data = args[0] if args else kwargs
	doctype = data.get("doctype")
	cls = CONTROLLERS.get(doctype, Document)
	return cls(data)


def new_doc(doctype, **kwargs):
	doc = get_doc({"doctype": doctype})
	object.__setattr__(doc, "_islocal", True)
	doc.__islocal = 1
	doc.update(kwargs)
	return doc


def get_all(doctype, *args, **kwargs):
	# frappe.get_all forces ignore_permissions=True.
	filters = kwargs.get("filters") or {}
	fields = kwargs.get("fields")
	pluck = kwargs.get("pluck")
	rows = []
	for row in world.store.get(doctype, {}).values():
		if all(row.get(key) == value for key, value in filters.items()):
			rows.append(_copy_row(row))
	if pluck:
		return [row.get(pluck) for row in rows]
	if fields:
		return [_dict({key: row.get(key) for key in fields}) for row in rows]
	return [_dict(row) for row in rows]


def get_value(doctype, filters, fieldname="name", as_dict=False, cache=False, order_by=None):
	name = filters if isinstance(filters, str) else (filters or {}).get("name")
	row = store_get(doctype, name)
	if row is None and doctype == "DocType" and name in world.metas:
		row = {"name": name}
	if row is None:
		return None
	if isinstance(fieldname, (list, tuple)):
		payload = {field: row.get(field) for field in fieldname}
		return _dict(payload) if as_dict else payload
	if fieldname == "*":
		return _dict(_copy_row(row))
	if as_dict:
		return _dict({fieldname: row.get(fieldname)})
	return row.get(fieldname)


def set_value(doctype, name, field, value=None, update_modified=True, **kwargs):
	# frappe/database/database.py Database.set_value writes the row.
	# It does not call has_permission.
	row = world.store[doctype][name]
	updates = field if isinstance(field, dict) else {field: value}
	for key, updated in updates.items():
		row[key] = updated
		world.writes.append((doctype, name, key, updated))
	return updated if not isinstance(field, dict) else updates


def exists(doctype, name=None):
	if name is None:
		return doctype in world.metas or doctype in world.store
	if doctype == "DocType":
		return name in world.metas
	return name in world.store.get(doctype, {})


def table_exists(doctype):
	return doctype in world.metas


def only_for(roles, message=False):
	# frappe.only_for. flags.in_test is false here, so the role check runs.
	if frappe.local.flags.in_test or frappe.local.session.user == "Administrator":
		return
	if isinstance(roles, str):
		roles = (roles,)
	if set(roles).isdisjoint(world.roles.get(frappe.session.user, [])):
		raise PermissionError("Not permitted")


def whitelist(allow_guest=False, xss_safe=False, methods=None):
	def inner(fn):
		world.whitelisted.append(fn)
		if allow_guest:
			world.guest_methods.append(fn)
		return fn

	return inner


def is_whitelisted(method):
	# frappe.is_whitelisted. Guest cannot call these methods.
	is_guest = frappe.session.user == "Guest"
	if method not in world.whitelisted or (is_guest and method not in world.guest_methods):
		raise PermissionError("Method not allowed")


def throw(message, exc=None, **kwargs):
	if exc is None:
		exc = ValidationError
	if isinstance(exc, type):
		raise exc(message)
	raise exc


def install_frappe():
	global frappe, world
	world = World()
	module = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	local = _Local()
	module.local = local
	module.session = local.session
	module.whitelist = whitelist
	module.only_for = only_for
	module.throw = throw
	module._ = lambda message, *args, **kwargs: message
	module.get_doc = get_doc
	module.new_doc = new_doc
	module.get_all = get_all
	module.get_meta = get_meta
	module.has_permission = has_permission
	module.PermissionError = PermissionError
	module.ValidationError = ValidationError
	module.LinkValidationError = LinkValidationError
	module.DoesNotExistError = DoesNotExistError
	module.db = _dict(
		get_value=get_value,
		set_value=set_value,
		exists=exists,
		table_exists=table_exists,
	)
	utils.today = lambda: "2026-12-12"
	document.Document = Document
	document.get_doc = get_doc
	model.document = document
	module.model = model
	module.utils = utils
	sys.modules["frappe"] = module
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	frappe = module


class World:
	def __init__(self):
		self.store = {}
		self.metas = {}
		self.writes = []
		self.counters = {}
		self.whitelisted = []
		self.guest_methods = []
		self.swap = None
		self.roles = {
			MANAGER: ["Accounts Manager"],
			ACCOUNTS_USER: ["Accounts User"],
			"Guest": ["Guest"],
		}
		self.user_permissions = {
			MANAGER: {"Company": [{"doc": ALLOWED, "applicable_for": None}]},
			ACCOUNTS_USER: {"Company": [{"doc": ALLOWED, "applicable_for": None}]},
		}

	def reset(self):
		self.store = {}
		self.writes = []
		self.counters = {}
		self.swap = None
		self._seed()

	def _seed(self):
		self._put("Company", ALLOWED, {"name": ALLOWED})
		self._put("Company", OTHER, {"name": OTHER})
		self._put("Customer", CUSTOMER, {"name": CUSTOMER, "customer_name": CUSTOMER})
		self._put(
			"Sales Invoice",
			INVOICE,
			_invoice(INVOICE, ALLOWED),
		)
		self._put(
			"Sales Invoice",
			OTHER_INVOICE,
			_invoice(OTHER_INVOICE, OTHER, on_hold=1, is_on_hold=1),
		)
		self._put(
			"Sales Invoice",
			SAME_COMPANY_INVOICE,
			_invoice(SAME_COMPANY_INVOICE, ALLOWED, on_hold=1),
		)
		self._put("Dunning", DUNNING, _dunning(DUNNING, ALLOWED))
		self._put("Dunning", OTHER_DUNNING, _dunning(OTHER_DUNNING, OTHER))
		self._put(
			"Overdue Payment",
			"OVP-A",
			{
				"name": "OVP-A",
				"sales_invoice": INVOICE,
				"parent": DUNNING,
				"parenttype": "Dunning",
				"parentfield": "overdue_payments",
			},
		)
		self._put(
			"Overdue Payment",
			"OVP-B",
			{
				"name": "OVP-B",
				"sales_invoice": OTHER_INVOICE,
				"parent": OTHER_DUNNING,
				"parenttype": "Dunning",
				"parentfield": "overdue_payments",
			},
		)

	def _put(self, doctype, name, values):
		row = dict(values)
		row["doctype"] = doctype
		row["name"] = name
		self.store.setdefault(doctype, {})[name] = row


def _invoice(name, company, on_hold=0, is_on_hold=0):
	return {
		"name": name,
		"company": company,
		"customer": CUSTOMER,
		"on_hold": on_hold,
		"is_on_hold": is_on_hold,
		"docstatus": 1,
		"hero_dispute": None,
		"hero_dispute_status": None,
	}


def _dunning(name, company):
	return {
		"name": name,
		"company": company,
		"customer": CUSTOMER,
		"status": "Unresolved",
		"docstatus": 1,
	}


def _load_meta(path):
	data = json.loads(Path(path).read_text())
	return Meta(data["name"], data["fields"], data.get("permissions") or [])


def _build_metas():
	root = Path(__file__).resolve().parents[1]
	dispute = root / "dispute_desk" / "doctype"
	world.metas["Hero Invoice Action"] = _load_meta(
		dispute / "hero_invoice_action" / "hero_invoice_action.json"
	)
	world.metas["Hero Dispute"] = _load_meta(dispute / "hero_dispute" / "hero_dispute.json")
	world.metas["Hero Dispute Release"] = _load_meta(
		dispute / "hero_dispute_release" / "hero_dispute_release.json"
	)
	world.metas["Hero Dispute Release"].istable = 1
	world.metas["Sales Invoice"] = Meta(
		"Sales Invoice",
		[
			{"fieldname": "company", "fieldtype": "Link", "options": "Company"},
			{"fieldname": "customer", "fieldtype": "Link", "options": "Customer"},
			{"fieldname": "on_hold", "fieldtype": "Check"},
			{"fieldname": "is_on_hold", "fieldtype": "Check"},
			{"fieldname": "hero_dispute", "fieldtype": "Link", "options": "Hero Dispute"},
			{"fieldname": "hero_dispute_status", "fieldtype": "Data"},
			{"fieldname": "docstatus", "fieldtype": "Int"},
		],
		_SALES_INVOICE_PERMS,
		is_submittable=1,
	)
	world.metas["Dunning"] = Meta(
		"Dunning",
		[
			{"fieldname": "company", "fieldtype": "Link", "options": "Company"},
			{"fieldname": "customer", "fieldtype": "Link", "options": "Customer"},
			{"fieldname": "status", "fieldtype": "Select"},
			{"fieldname": "docstatus", "fieldtype": "Int"},
			{"fieldname": "overdue_payments", "fieldtype": "Table", "options": "Overdue Payment"},
		],
		_DUNNING_PERMS,
		is_submittable=1,
	)
	world.metas["Overdue Payment"] = Meta(
		"Overdue Payment",
		[
			{"fieldname": "sales_invoice", "fieldtype": "Link", "options": "Sales Invoice"},
			{"fieldname": "parent", "fieldtype": "Data"},
			{"fieldname": "parenttype", "fieldtype": "Data"},
		],
		[],
		istable=1,
	)
	for name in ("Company", "Customer", "DocType"):
		world.metas[name] = Meta(
			name,
			[{"fieldname": "name", "fieldtype": "Data"}],
			[{"role": "Accounts Manager", "permlevel": 0, "read": 1, "write": 1, "create": 1}],
		)


def login(user):
	frappe.session.user = user
	frappe.local.session.user = user
	frappe.local.flags.in_test = False


def dispatch(method, **kwargs):
	is_whitelisted(method)
	return method(**kwargs)


def attempt(method, **kwargs):
	try:
		return dispatch(method, **kwargs)
	except (PermissionError, ValidationError):
		return None


def value(doctype, name, field):
	return world.store[doctype][name][field]


def actions():
	return list(world.store.get("Hero Invoice Action", {}).values())


install_frappe()
_build_metas()

from frappehero.dispute_desk.api import raise_dispute, register_invoice_action
from frappehero.dispute_desk.doctype.hero_dispute.hero_dispute import HeroDispute
from frappehero.dispute_desk.doctype.hero_invoice_action.hero_invoice_action import (
	HeroInvoiceAction,
)

CONTROLLERS["Hero Dispute"] = HeroDispute
CONTROLLERS["Hero Invoice Action"] = HeroInvoiceAction


class ReleasePermissionTest(unittest.TestCase):
	def setUp(self):
		world.reset()
		login(MANAGER)

	def test_guest_cannot_call_the_whitelisted_methods(self):
		login("Guest")
		with self.assertRaises(PermissionError):
			dispatch(
				register_invoice_action,
				sales_invoice=INVOICE,
				action_kind="Hold",
				company=ALLOWED,
				source_doctype="Sales Invoice",
				source_name=OTHER_INVOICE,
				state="on_hold",
			)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "on_hold"), 1)

	def test_accounts_user_cannot_register_or_release(self):
		login(ACCOUNTS_USER)
		with self.assertRaises(PermissionError):
			dispatch(
				register_invoice_action,
				sales_invoice=INVOICE,
				action_kind="Hold",
				company=ALLOWED,
				customer=CUSTOMER,
				source_doctype="Sales Invoice",
				source_name=OTHER_INVOICE,
				state="on_hold",
			)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "on_hold"), 1)
		self.assertEqual(actions(), [])

	def test_other_company_hold_stays_when_the_action_names_it(self):
		self._register_and_dispute(
			action_kind="Hold",
			source_doctype="Sales Invoice",
			source_name=OTHER_INVOICE,
			state="on_hold",
		)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "on_hold"), 1)
		self.assertFalse(self._writes("Sales Invoice", OTHER_INVOICE, "on_hold"))
		self._assert_sources_are_the_disputed_invoice()

	def test_other_company_is_on_hold_stays_when_the_action_names_it(self):
		self._register_and_dispute(
			action_kind="Hold",
			source_doctype="Sales Invoice",
			source_name=OTHER_INVOICE,
			state="is_on_hold",
		)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "is_on_hold"), 1)
		self.assertFalse(self._writes("Sales Invoice", OTHER_INVOICE, "is_on_hold"))
		self._assert_sources_are_the_disputed_invoice()

	def test_other_company_dunning_stays_unresolved_when_the_action_names_it(self):
		self._register_and_dispute(
			action_kind="Dunning",
			source_doctype="Dunning",
			source_name=OTHER_DUNNING,
			state="Unresolved",
		)
		self.assertEqual(value("Dunning", OTHER_DUNNING, "status"), "Unresolved")
		self.assertFalse(self._writes("Dunning", OTHER_DUNNING, "status"))
		self._assert_sources_are_the_disputed_invoice()

	def test_same_company_invoice_that_is_not_the_dispute_keeps_its_hold(self):
		# The caller can write both invoices. The dispute authorizes INVOICE.
		# Clearing SAME_COMPANY_INVOICE is still the wrong document. After the
		# write permission check, a second read of the action sees OTHER_INVOICE.
		attempt(
			register_invoice_action,
			sales_invoice=INVOICE,
			action_kind="Hold",
			company=ALLOWED,
			customer=CUSTOMER,
			source_doctype="Sales Invoice",
			source_name=SAME_COMPANY_INVOICE,
			state="on_hold",
		)
		world.swap = {
			"doctype": "Sales Invoice",
			"name": SAME_COMPANY_INVOICE,
			"source": OTHER_INVOICE,
		}
		self._raise(INVOICE, ALLOWED)
		self.assertEqual(value("Sales Invoice", SAME_COMPANY_INVOICE, "on_hold"), 1)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "on_hold"), 1)
		self.assertFalse(self._writes("Sales Invoice", SAME_COMPANY_INVOICE, "on_hold"))
		self.assertFalse(self._writes("Sales Invoice", OTHER_INVOICE, "on_hold"))

	def test_dispute_on_an_unwritable_invoice_does_not_release_its_hold_or_dunning(self):
		# No planted action. collect_actions reads the invoice hold and the
		# dunning child row that names that invoice, then apply_releases writes them.
		self._raise(OTHER_INVOICE, OTHER)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "on_hold"), 1)
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "is_on_hold"), 1)
		self.assertEqual(value("Dunning", OTHER_DUNNING, "status"), "Unresolved")
		self.assertFalse(self._writes("Sales Invoice", OTHER_INVOICE, "on_hold"))
		self.assertFalse(self._writes("Dunning", OTHER_DUNNING, "status"))

	def test_hold_and_dunning_on_the_disputed_invoice_are_released(self):
		world.store["Sales Invoice"][INVOICE]["on_hold"] = 1
		dispatch(
			register_invoice_action,
			sales_invoice=INVOICE,
			action_kind="Hold",
			company=ALLOWED,
			customer=CUSTOMER,
			source_doctype="Sales Invoice",
			source_name=INVOICE,
			state="on_hold",
		)
		dispatch(
			raise_dispute,
			reference_doctype="Sales Invoice",
			reference_name=INVOICE,
			sales_invoice=INVOICE,
			company=ALLOWED,
			customer=CUSTOMER,
			reason="Short delivery",
			dispute_date="2026-12-12",
		)
		self.assertEqual(value("Sales Invoice", INVOICE, "on_hold"), 0)
		self.assertEqual(value("Dunning", DUNNING, "status"), "Resolved")
		self.assertEqual(value("Sales Invoice", OTHER_INVOICE, "on_hold"), 1)
		self.assertEqual(value("Dunning", OTHER_DUNNING, "status"), "Unresolved")

	def _register_and_dispute(self, action_kind, source_doctype, source_name, state):
		attempt(
			register_invoice_action,
			sales_invoice=INVOICE,
			action_kind=action_kind,
			company=ALLOWED,
			customer=CUSTOMER,
			source_doctype=source_doctype,
			source_name=source_name,
			state=state,
		)
		self._raise(INVOICE, ALLOWED)

	def _raise(self, invoice, company):
		attempt(
			raise_dispute,
			reference_doctype="Sales Invoice",
			reference_name=invoice,
			sales_invoice=invoice,
			company=company,
			customer=CUSTOMER,
			reason="Short delivery",
			dispute_date="2026-12-12",
		)

	def _writes(self, doctype, name, field):
		return [item for item in world.writes if item[:3] == (doctype, name, field)]

	def _assert_sources_are_the_disputed_invoice(self):
		for action in actions():
			source_doctype = action.get("source_doctype")
			source_name = action.get("source_name")
			self.assertTrue(
				has_permission(source_doctype, "read", source_name),
				f"{source_doctype} {source_name} is not readable",
			)
			if source_doctype == "Sales Invoice":
				self.assertEqual(source_name, action.get("sales_invoice"))
			if source_doctype == "Dunning":
				linked = [
					row.get("sales_invoice")
					for row in world.store.get("Overdue Payment", {}).values()
					if row.get("parent") == source_name and row.get("parenttype") == "Dunning"
				]
				self.assertIn(action.get("sales_invoice"), linked)


if __name__ == "__main__":
	unittest.main()
