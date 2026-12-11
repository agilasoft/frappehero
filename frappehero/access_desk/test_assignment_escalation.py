# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Assignment must not grant rights the signed-in user does not already have.

These tests drive the ToDo insert and DocShare save that Frappe runs when a
signed-in user creates an assignment. They fail while that path shares a
document the caller could not already read, write, share, or submit.

The Frappe stand-in follows the framework code this app runs on. Document
insert, link checks, role permissions, DocShare, and the share API are the
v16.65.0 behavior (the same share bypass is in v15.130.1). Invoice permissions
are the ERPNext v16.63.0 rows. Versions are the ones named by
``pyproject.toml`` (Frappe and ERPNext >=15,<18); these are the current
releases inside that range.
"""

import importlib
import inspect
import sys
import types
import unittest

SHARE_BITS = ("read", "write", "share", "submit")

# ERPNext v16.63.0 permission rows. permlevel 0 is what a document check uses.
# Sales Invoice also grants All read at permlevel 1, which does not open the document.
INVOICE_PERMISSIONS = {
	"Sales Invoice": [
		{
			"role": "Accounts Manager",
			"permlevel": 0,
			"read": 1,
			"write": 1,
			"create": 1,
			"submit": 1,
			"share": 1,
		},
		{
			"role": "Accounts User",
			"permlevel": 0,
			"read": 1,
			"write": 1,
			"create": 1,
			"submit": 1,
			"share": 1,
		},
		{"role": "All", "permlevel": 1, "read": 1},
	],
	"Purchase Invoice": [
		{
			"role": "Accounts User",
			"permlevel": 0,
			"read": 1,
			"write": 1,
			"create": 1,
			"submit": 1,
			"share": 1,
		},
		{"role": "Purchase User", "permlevel": 0, "read": 1},
		{
			"role": "Accounts Manager",
			"permlevel": 0,
			"read": 1,
			"write": 1,
			"create": 1,
			"submit": 1,
			"share": 1,
		},
	],
	"Payment Entry": [
		{
			"role": "Accounts User",
			"permlevel": 0,
			"read": 1,
			"write": 1,
			"create": 1,
			"submit": 1,
			"share": 1,
		},
		{
			"role": "Accounts Manager",
			"permlevel": 0,
			"read": 1,
			"write": 1,
			"create": 1,
			"submit": 1,
			"share": 1,
		},
	],
}

# Frappe v16.65.0 frappe/desk/doctype/todo/todo.json. All can create a ToDo.
TODO_PERMISSIONS = [
	{
		"role": "All",
		"permlevel": 0,
		"create": 1,
		"delete": 1,
		"read": 1,
		"write": 1,
		"share": 1,
	},
	{
		"role": "System Manager",
		"permlevel": 0,
		"create": 1,
		"read": 1,
		"write": 1,
		"share": 1,
	},
]


class PermissionError(Exception):
	pass


class LinkValidationError(Exception):
	pass


class MandatoryError(Exception):
	pass


class Flags:
	def __init__(self):
		self._values = {}

	def get(self, key, default=None):
		return self._values.get(key, default)

	def __getattr__(self, key):
		return self._values.get(key)

	def __setattr__(self, key, value):
		if key == "_values":
			object.__setattr__(self, key, value)
		else:
			self._values[key] = value

	def clear(self):
		self._values.clear()


def cint(value):
	try:
		return int(value or 0)
	except (TypeError, ValueError):
		return 1 if value else 0


class Meta:
	def __init__(self, name, permissions, is_submittable=0):
		self.name = name
		self.permissions = permissions
		self.is_submittable = is_submittable
		self.istable = 0
		self.is_virtual = 0
		self.issingle = 0


class Document:
	"""The slice of frappe.model.document.Document these hooks run."""

	def __init__(self, doctype):
		self._values = {"doctype": doctype, "docstatus": 0}
		self.flags = Flags()
		self.meta = _state.site.meta(doctype)

	def get(self, key, default=None):
		if key == "doctype":
			return self.doctype
		return self._values.get(key, default)

	def set(self, key, value):
		self._values[key] = value

	def __setattr__(self, key, value):
		if key in {"_values", "flags", "meta", "doctype"}:
			object.__setattr__(self, key, value)
		else:
			self._values[key] = value

	def __getattr__(self, key):
		try:
			return self._values[key]
		except KeyError as exc:
			raise AttributeError(key) from exc

	def update(self, values):
		for key, value in values.items():
			setattr(self, key, value)
		return self

	def insert(self, ignore_permissions=None):
		# frappe/model/document.py insert, v16.65.0 lines 677-744.
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		self.set("__islocal", True)
		_state.site.apply_defaults(self)
		self.modified_by = _state.site.user
		self.owner = self.modified_by
		self.check_permission("create")
		_state.site.validate_links(self)
		_state.site.validate_mandatory(self)
		_state.site.run_method(self, "before_insert")
		if not self.get("name"):
			self.name = _state.site.next_name(self.doctype)
		# run_before_save_methods runs validate and before_save before the row is stored.
		_state.site.run_method(self, "validate")
		_state.site.run_method(self, "before_save")
		_state.site.store(self)
		_state.site.run_method(self, "after_insert")
		self.set("__islocal", False)
		return self

	def save(self, ignore_permissions=None):
		# _save delegates a new document to insert. v16.65.0 lines 798-818.
		if ignore_permissions is not None:
			self.flags.ignore_permissions = ignore_permissions
		if self.get("__islocal") or not self.get("name"):
			return self.insert()
		self.check_permission("write")
		_state.site.prepare_transition(self)
		_state.site.validate_links(self)
		_state.site.run_method(self, "validate")
		_state.site.run_method(self, "before_save")
		_state.site.store(self)
		return self

	def submit(self):
		# submit sets docstatus then save, which checks submit. v16.65.0 lines 1402-1445 and 1673-1675.
		self.docstatus = 1
		return self.save()

	def check_permission(self, permtype="read"):
		if not self.has_permission(permtype):
			raise PermissionError(permtype)

	def has_permission(self, permtype="read", user=None):
		if self.flags.ignore_permissions:
			return True
		return _state.site.has_permission(self.doctype, permtype, self, user=user)

	def add_comment(self, comment_type="Comment", text=None, comment_email=None, comment_by=None):
		# add_comment inserts with ignore_permissions, so it does not roll the share back.
		# frappe/model/document.py lines 2074-2095, v16.65.0.
		_state.site.comments.append(
			{
				"comment_type": comment_type,
				"reference_doctype": self.doctype,
				"reference_name": self.name,
				"content": text or comment_type,
			}
		)

	def run_method(self, method, *args, **kwargs):
		_state.site.run_method(self, method, *args, **kwargs)


class Site:
	def __init__(self):
		self.user = "Guest"
		self.flags = Flags()
		self.users = {}
		self.roles = {}
		self.metas = {}
		self.docs = {}
		self.shares = []
		self.comments = []
		self.events = []
		self.share_writes = []
		self.exists_calls = {}
		self.second_exists = {}
		self.swap_after_check = None
		self.active_todo = None
		self.request_reference = None
		self.names = 0
		self.settings = {"disable_document_sharing": 0}
		self._prior = None
		self.add_meta("ToDo", TODO_PERMISSIONS, is_submittable=0)
		self.add_meta("DocShare", [], is_submittable=0)
		self.add_meta("Note", [], is_submittable=0)
		for name, rows in INVOICE_PERMISSIONS.items():
			self.add_meta(name, rows, is_submittable=1)
		# A reviewer who may read and share an invoice, and may not write or submit it.
		self.metas["Sales Invoice"].permissions.append(
			{"role": "Billing Reviewer", "permlevel": 0, "read": 1, "share": 1}
		)

	def add_meta(self, name, permissions, is_submittable):
		self.metas[name] = Meta(name, [dict(row) for row in permissions], is_submittable)

	def meta(self, name):
		return self.metas[name]

	def add_user(self, name, user_type="System User", roles=()):
		self.users[name] = {"name": name, "user_type": user_type, "enabled": 1}
		self.roles[name] = list(roles)

	def add_doc(self, doctype, name, **fields):
		self.docs[(doctype, name)] = {"doctype": doctype, "name": name, "docstatus": 0, **fields}

	def next_name(self, doctype):
		self.names += 1
		return f"{doctype}-{self.names}"

	def roles_for(self, user):
		# frappe/permissions.py get_roles, v16.65.0 lines 548-574.
		if user == "Guest" or not user:
			return ["Guest"]
		roles = list(self.roles.get(user, []))
		roles.extend(["All", "Guest"])
		if self.users.get(user, {}).get("user_type") == "System User":
			roles.append("Desk User")
		return roles

	def role_permissions(self, user, doctype):
		# get_role_permissions keeps permlevel 0 only. v16.65.0 lines 316-340.
		roles = set(self.roles_for(user))
		meta = self.metas[doctype]
		granted = {bit: 0 for bit in ("read", "write", "create", "delete", "submit", "share")}
		for row in meta.permissions:
			if row.get("role") not in roles or int(row.get("permlevel") or 0) != 0:
				continue
			for bit in granted:
				if row.get(bit):
					granted[bit] = 1
		if not meta.is_submittable:
			granted["submit"] = 0
		return granted

	def share_rows(self, user, doctype, name, bit):
		return [
			row
			for row in self.shares
			if row["user"] == user
			and row["share_doctype"] == doctype
			and row["share_name"] == name
			and row.get(bit)
		]

	def has_permission(self, doctype, ptype="read", doc=None, user=None, *, record=True):
		# frappe/permissions.py has_permission, v16.65.0 lines 81-226.
		if not user:
			user = self.user
		name = None
		if doc is not None and not isinstance(doc, str | int):
			doctype = doc.doctype
			name = doc.get("name")
		elif doc is not None:
			name = doc
		if user == "Administrator":
			allowed = True
		elif ptype == "share" and cint(self.settings.get("disable_document_sharing")):
			allowed = False
		else:
			allowed = bool(self.role_permissions(user, doctype).get(ptype))
			if not allowed and name and ptype in SHARE_BITS:
				allowed = bool(self.share_rows(user, doctype, name, ptype))
			if not allowed and doctype == "ToDo" and doc is not None and not isinstance(doc, str | int):
				# Controller can deny. Owner may still pass. todo.py lines 164-172, v16.65.0.
				allowed = self.todo_controller_allows(doc, ptype, user)
				if allowed:
					allowed = bool(self.role_permissions(user, "ToDo").get(ptype))
		if record and user == self.user and ptype in SHARE_BITS and name and doctype != "ToDo":
			self.events.append(
				{
					"kind": "check",
					"doctype": doctype,
					"name": str(name),
					"ptype": ptype,
					"allowed": bool(allowed),
				}
			)
			watched = self.swap_after_check
			if allowed and watched and (doctype, str(name)) == (watched[0], watched[1]) and self.active_todo:
				self.active_todo.reference_name = watched[2]
				if len(watched) > 3:
					self.active_todo.reference_type = watched[3]
		return bool(allowed)

	def todo_controller_allows(self, doc, ptype, user):
		# Automatic roles are removed before the role short-circuit. Owner still matches.
		automatic = {"Guest", "All", "Desk User", "Administrator"}
		extra = set(self.roles_for(user)) - automatic
		if extra.intersection({"System Manager"}):
			return True
		return doc.get("allocated_to") == user or doc.get("assigned_by") == user or doc.get("owner") == user

	def prior_permission(self, user, doctype, name, ptype):
		return bool(self._prior.get((user, doctype, str(name), ptype)))

	def begin_request(self, user, reference=None):
		self.user = user
		self.flags.clear()
		self.events = []
		self.share_writes = []
		self.active_todo = None
		self.request_reference = reference
		self._prior = {}
		for doctype, name in list(self.docs):
			for person in {*self.users, user}:
				for bit in SHARE_BITS:
					self._prior[(person, doctype, name, bit)] = self.has_permission(
						doctype, bit, name, user=person, record=False
					)
		self._share_snapshot = [dict(row) for row in self.shares]
		self._doc_snapshot = {key: dict(value) for key, value in self.docs.items()}

	def rollback_request(self):
		self.shares = [dict(row) for row in self._share_snapshot]
		self.docs = {key: dict(value) for key, value in self._doc_snapshot.items()}

	def request(self, user, fn, reference=None):
		self.begin_request(user, reference)
		try:
			return fn()
		except (PermissionError, LinkValidationError, MandatoryError):
			self.rollback_request()
			raise

	def apply_defaults(self, doc):
		if doc.doctype == "ToDo":
			if not doc.get("status"):
				doc.status = "Open"
			if not doc.get("priority"):
				doc.priority = "Medium"

	def validate_mandatory(self, doc):
		if doc.doctype == "ToDo" and not doc.get("description"):
			raise MandatoryError("description")

	def validate_links(self, doc):
		# get_invalid_links reads the database and does not check permission.
		# frappe/model/document.py lines 3109-3158, v16.65.0. database.py has no permission check.
		if doc.doctype != "ToDo":
			return
		reference_type = doc.get("reference_type")
		reference_name = doc.get("reference_name")
		if reference_type:
			if reference_type not in self.metas:
				raise LinkValidationError(reference_type)
			if reference_name:
				found = self.get_value(reference_type, reference_name, "name")
				if not found:
					raise LinkValidationError(reference_name)
				doc.reference_name = found
		allocated_to = doc.get("allocated_to")
		if allocated_to and allocated_to not in self.users:
			raise LinkValidationError(allocated_to)

	def validate_select(self, doc):
		if doc.doctype == "ToDo" and doc.get("status") not in {"Open", "Closed", "Cancelled"}:
			raise LinkValidationError(doc.get("status"))

	def prepare_transition(self, doc):
		previous = self.docs.get((doc.doctype, doc.name), {})
		previous_status = previous.get("docstatus", 0)
		if previous_status == 0 and doc.docstatus == 1:
			doc.check_permission("submit")

	def store(self, doc):
		self.docs[(doc.doctype, doc.name)] = {
			key: doc.get(key) for key in list(doc._values) if key != "__islocal"
		}
		self.docs[(doc.doctype, doc.name)]["doctype"] = doc.doctype
		self.docs[(doc.doctype, doc.name)]["name"] = doc.name
		if doc.doctype == "DocShare":
			self.record_share_write(doc, bool(doc.flags.get("ignore_share_permission")))

	def get_value(self, doctype, filters, fieldname="name", **kwargs):
		if doctype == "DocType":
			if filters not in self.metas:
				return None
			if fieldname == "is_submittable":
				return self.metas[filters].is_submittable
			return filters
		if doctype == "User":
			return filters if filters in self.users else None
		if doctype == "DocShare" and isinstance(filters, dict):
			for row in self.shares:
				if all(row.get(key) == value for key, value in filters.items()):
					fields = fieldname if isinstance(fieldname, list | tuple) else [fieldname]
					return {field: row.get(field) for field in fields}
			return None
		if isinstance(filters, str | int):
			row = self.docs.get((doctype, filters))
			if not row:
				return None
			if fieldname in ("name", ["name"]):
				return row["name"]
			return row.get(fieldname)
		return None

	def exists(self, doctype, name=None, cache=False, debug=False):
		# exists is get_value without a permission check. database.py lines 1314-1347, v16.65.0.
		key = (doctype, name if isinstance(name, str | int) else None)
		self.exists_calls[key] = self.exists_calls.get(key, 0) + 1
		if self.exists_calls[key] > 1 and key in self.second_exists:
			return self.second_exists[key]
		found = self.get_value(doctype, name, "name")
		return found

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			doc = Document(doctype["doctype"])
			doc.update(doctype)
			doc.set("__islocal", True)
			return doc
		if doctype == "DocShare":
			row = next(item for item in self.shares if item["name"] == name)
			doc = Document("DocShare")
			doc.update(row)
			doc.set("__islocal", False)
			return doc
		row = self.docs[(doctype, name)]
		doc = Document(doctype)
		doc.update(row)
		doc.set("__islocal", False)
		return doc

	def new_doc(self, doctype):
		doc = Document(doctype)
		doc.set("__islocal", True)
		return doc

	def run_method(self, doc, method, *args, **kwargs):
		if doc.doctype == "ToDo" and method == "validate":
			self.validate_select(doc)
			return
		if doc.doctype == "DocShare" and method == "validate":
			self.validate_docshare(doc)
			return
		if doc.doctype == "DocShare" and method == "after_insert":
			target = self.get_doc(doc.share_doctype, doc.share_name)
			target.add_comment("Shared", "shared")
			return
		for handler in self.doc_hooks(doc.doctype, method):
			if _accepts_method(handler):
				handler(doc, method, *args, **kwargs)
			else:
				handler(doc, *args, **kwargs)

	def doc_hooks(self, doctype, method):
		# frappe/__init__.py get_doc_hooks, v16.65.0 lines 958-972, reads this app's hooks.py.
		import frappehero.hooks as app_hooks

		events = app_hooks.doc_events.get(doctype, {}).get(method, [])
		if isinstance(events, str):
			events = [events]
		resolved = []
		for path in events:
			module_name, func_name = path.rsplit(".", 1)
			resolved.append(getattr(importlib.import_module(module_name), func_name))
		return resolved

	def validate_docshare(self, doc):
		# frappe/core/doctype/docshare/docshare.py validate, v16.65.0 lines 34-70.
		if not doc.get("user"):
			raise MandatoryError("user")
		if not doc.flags.get("ignore_share_permission") and not self.has_permission(
			doc.share_doctype, "share", doc.share_name
		):
			raise PermissionError("share")
		if doc.get("submit") and not cint(self.get_value("DocType", doc.share_doctype, "is_submittable")):
			raise PermissionError("submit")
		if doc.get("share") or doc.get("write") or doc.get("submit"):
			doc.read = 1
		if doc.get("submit"):
			doc.write = 1
		target = self.get_doc(doc.share_doctype, doc.share_name)
		target.run_method("validate_share", doc)

	def add_docshare(
		self,
		doctype,
		name,
		user=None,
		read=1,
		write=0,
		submit=0,
		share=0,
		everyone=0,
		flags=None,
		notify=0,
		**kwargs,
	):
		# frappe/share.py add_docshare, v16.65.0 lines 60-101. v15.130.1 lines 58-90 match the flag.
		if not user:
			user = self.user
		share_perms = {"read": 1, "write": cint(write), "submit": cint(submit), "share": cint(share)}
		if not (flags or {}).get("ignore_share_permission"):
			self.check_share_permission(doctype, name, share_perms)
		existing = self.share_name(doctype, name, user)
		if existing:
			doc = self.get_doc("DocShare", existing)
		else:
			doc = self.new_doc("DocShare")
			doc.update(
				{
					"user": user,
					"share_doctype": doctype,
					"share_name": str(name),
					"everyone": cint(everyone),
					"name": self.next_name("DocShare"),
				}
			)
		if flags:
			for key, value in flags.items():
				setattr(doc.flags, key, value)
		doc.update(share_perms)
		doc.save(ignore_permissions=True)
		return doc

	def check_share_permission(self, doctype, name, permissions):
		# frappe/share.py check_share_permission, v16.65.0 lines 244-278.
		if not self.has_permission(doctype, "share", name):
			raise PermissionError("share")
		for ptype in ("read", "write", "submit"):
			if cint(permissions.get(ptype)) and not self.has_permission(doctype, ptype, name):
				raise PermissionError(ptype)

	def share_name(self, doctype, name, user):
		for row in self.shares:
			if row["share_doctype"] == doctype and row["share_name"] == str(name) and row["user"] == user:
				return row["name"]
		return None

	def record_share_write(self, doc, ignored):
		row = {
			"name": doc.name,
			"user": doc.user,
			"share_doctype": doc.share_doctype,
			"share_name": str(doc.share_name),
			"read": cint(doc.get("read")),
			"write": cint(doc.get("write")),
			"share": cint(doc.get("share")),
			"submit": cint(doc.get("submit")),
			"ignored_share_permission": bool(ignored),
			"event_count": len(self.events),
		}
		self.share_writes.append(dict(row))
		for index, existing in enumerate(self.shares):
			if existing["name"] == row["name"]:
				self.shares[index] = row
				return
		self.shares.append(row)

	def create_doc(self, doctype, data):
		# frappe/api/v1.py create_doc, v16.65.0 lines 42-45. POST /api/resource/{doctype}.
		payload = dict(data)
		payload.pop("doctype", None)
		doc = self.new_doc(doctype)
		doc.update(payload)
		if doctype == "ToDo":
			self.active_todo = doc
		return doc.insert()

	def post_resource(self, user, doctype, data):
		reference = None
		if doctype == "ToDo":
			reference = (data.get("reference_type"), data.get("reference_name"))
		return self.request(user, lambda: self.create_doc(doctype, data), reference)

	def assign_to(self, user, doctype, name, assign_to):
		# frappe/desk/form/assign_to.py add/_add, v16.65.0 lines 44-134.
		# The whitelisted method checks read, then inserts the ToDo.
		reference = (doctype, name)

		def run():
			target = self.get_doc(doctype, name)
			target.check_permission("read")
			todo = self.new_doc("ToDo")
			self.active_todo = todo
			todo.update(
				{
					"doctype": "ToDo",
					"allocated_to": assign_to,
					"reference_type": doctype,
					"reference_name": str(name),
					"description": f"Assignment for {doctype} {name}",
					"status": "Open",
					"assigned_by": user,
				}
			)
			todo.insert(ignore_permissions=True)
			target = self.get_doc(doctype, name)
			if not self.has_permission(doctype, "read", target, user=assign_to):
				if cint(self.settings.get("disable_document_sharing")):
					raise PermissionError("share")
				self.add_docshare(doctype, str(name), assign_to)

		return self.request(user, run, reference)

	def client_share(self, user, doctype, name, share_with, **bits):
		# Whitelisted frappe.share.add does not receive the ignore flag. v16.65.0 lines 22-47.
		def run():
			return self.add_docshare(
				doctype,
				name,
				user=share_with,
				read=bits.get("read", 1),
				write=bits.get("write", 0),
				submit=bits.get("submit", 0),
				share=bits.get("share", 0),
				flags=None,
			)

		return self.request(user, run, (doctype, name))

	def save_doc(self, user, doctype, name, **changes):
		def run():
			doc = self.get_doc(doctype, name)
			doc.update(changes)
			return doc.save()

		return self.request(user, run, (doctype, name))

	def submit_doc(self, user, doctype, name):
		def run():
			return self.get_doc(doctype, name).submit()

		return self.request(user, run, (doctype, name))


class _State:
	site = None


_state = _State()


def _accepts_method(func):
	kinds = [param.kind for param in inspect.signature(func).parameters.values()]
	positional = {
		inspect.Parameter.POSITIONAL_ONLY,
		inspect.Parameter.POSITIONAL_OR_KEYWORD,
	}
	return sum(1 for kind in kinds if kind in positional) > 1


def _install_frappe():
	if getattr(_install_frappe, "done", False):
		return
	frappe = types.ModuleType("frappe")
	share = types.ModuleType("frappe.share")

	frappe.PermissionError = PermissionError
	frappe.LinkValidationError = LinkValidationError

	class SessionProxy:
		@property
		def user(self):
			return _state.site.user

		@user.setter
		def user(self, value):
			_state.site.user = value

	frappe.session = SessionProxy()

	class FlagsProxy:
		def get(self, key, default=None):
			return _state.site.flags.get(key, default)

		def __getattr__(self, key):
			return _state.site.flags.get(key)

		def __setattr__(self, key, value):
			setattr(_state.site.flags, key, value)

	frappe.flags = FlagsProxy()

	class Database:
		def exists(self, *args, **kwargs):
			return _state.site.exists(*args, **kwargs)

		def get_value(self, *args, **kwargs):
			return _state.site.get_value(*args, **kwargs)

	frappe.db = Database()
	frappe.get_meta = lambda doctype: _state.site.meta(doctype)
	frappe.get_doc = lambda *args, **kwargs: _state.site.get_doc(*args, **kwargs)
	frappe.new_doc = lambda doctype, **kwargs: _state.site.new_doc(doctype).update(kwargs)
	frappe.get_system_settings = lambda key: _state.site.settings.get(key)
	frappe.get_cached_value = lambda doctype, name, field: 0
	frappe.has_permission = lambda *args, **kwargs: _state.site.has_permission(*args, **kwargs)

	def add_docshare(*args, **kwargs):
		return _state.site.add_docshare(*args, **kwargs)

	share.add_docshare = add_docshare
	share.add = add_docshare
	frappe.share = share
	sys.modules["frappe"] = frappe
	sys.modules["frappe.share"] = share
	_install_frappe.done = True


def _standard_site():
	site = Site()
	site.add_user("clerk@example.com")
	site.add_user("friend@example.com")
	site.add_user("buyer@example.com", roles=["Purchase User"])
	site.add_user("reviewer@example.com", roles=["Billing Reviewer"])
	site.add_user("manager@example.com", roles=["Accounts Manager"])
	site.add_doc("Sales Invoice", "SINV-0001", grand_total=1000)
	site.add_doc("Sales Invoice", "SINV-0002", grand_total=50)
	site.add_doc("Purchase Invoice", "PINV-0001", grand_total=800)
	site.add_doc("Payment Entry", "PE-0001", paid_amount=25)
	site.add_doc("Note", "NOTE-1")
	# The clerk can already open only this invoice, through an older share.
	site.shares.append(
		{
			"name": "prior-share",
			"user": "clerk@example.com",
			"share_doctype": "Sales Invoice",
			"share_name": "SINV-0002",
			"read": 1,
			"write": 1,
			"share": 1,
			"submit": 1,
			"ignored_share_permission": False,
		}
	)
	return site


def _use(site):
	_state.site = site
	return site


class AssignmentEscalationTests(unittest.TestCase):
	def setUp(self):
		_install_frappe()
		self.site = _use(_standard_site())

	def _todo(self, reference_type, reference_name, allocated_to, status="Open"):
		return {
			"description": "Open this document",
			"status": status,
			"allocated_to": allocated_to,
			"reference_type": reference_type,
			"reference_name": reference_name,
		}

	def _assign_by_todo(self, user, reference_type, reference_name, allocated_to, status="Open"):
		# A refusal before the share is written is the safe outcome. A share that
		# was inserted and then rejected still counts.
		try:
			self.site.post_resource(
				user,
				"ToDo",
				self._todo(reference_type, reference_name, allocated_to, status),
			)
		except PermissionError:
			return None
		return True

	def _assert_share_is_authorized(self):
		submitted = self.site.request_reference
		for row in self.site.share_writes:
			self.assertEqual(
				(row["share_doctype"], row["share_name"]),
				submitted,
				"the share must name the document from the request that was authorized",
			)
			self.assertFalse(
				row["ignored_share_permission"],
				"the share permission check has to run for the document being shared",
			)
			earlier = self.site.events[: row["event_count"]]
			for bit in SHARE_BITS:
				if not row[bit]:
					continue
				self.assertTrue(
					self.site.prior_permission(self.site.user, row["share_doctype"], row["share_name"], bit),
					f"{self.site.user} did not already have {bit} on {row['share_name']}",
				)
				self.assertTrue(
					any(
						event["allowed"]
						and event["doctype"] == row["share_doctype"]
						and event["name"] == row["share_name"]
						and event["ptype"] == bit
						for event in earlier
					),
					f"no {bit} check for {row['share_name']} before the share was written",
				)

	def test_clerk_cannot_open_edit_or_submit_a_sales_invoice_by_creating_a_todo(self):
		self.site.second_exists[("Sales Invoice", "SINV-0001")] = "SINV-0002"
		self.assertFalse(
			self.site.has_permission(
				"Sales Invoice", "read", "SINV-0001", user="clerk@example.com", record=False
			)
		)
		self._assign_by_todo("clerk@example.com", "Sales Invoice", "SINV-0001", "clerk@example.com")
		self._assert_share_is_authorized()
		self.assertFalse(self.site.share_rows("clerk@example.com", "Sales Invoice", "SINV-0001", "read"))
		with self.assertRaises(PermissionError):
			self.site.save_doc("clerk@example.com", "Sales Invoice", "SINV-0001", grand_total=1)
		self.assertEqual(self.site.docs[("Sales Invoice", "SINV-0001")]["grand_total"], 1000)
		with self.assertRaises(PermissionError):
			self.site.submit_doc("clerk@example.com", "Sales Invoice", "SINV-0001")
		self.assertEqual(self.site.docs[("Sales Invoice", "SINV-0001")]["docstatus"], 0)
		with self.assertRaises(PermissionError):
			self.site.client_share(
				"clerk@example.com",
				"Sales Invoice",
				"SINV-0001",
				"friend@example.com",
				read=1,
				write=1,
				submit=1,
				share=1,
			)
		self.assertFalse(self.site.share_rows("friend@example.com", "Sales Invoice", "SINV-0001", "read"))

	def test_clerk_cannot_take_purchase_invoices_or_payment_entries(self):
		for doctype, name in (("Purchase Invoice", "PINV-0001"), ("Payment Entry", "PE-0001")):
			with self.subTest(doctype=doctype):
				self.setUp()
				self._assign_by_todo("clerk@example.com", doctype, name, "clerk@example.com")
				self._assert_share_is_authorized()
				self.assertFalse(self.site.share_rows("clerk@example.com", doctype, name, "write"))
				with self.assertRaises(PermissionError):
					self.site.save_doc("clerk@example.com", doctype, name, grand_total=1)

	def test_clerk_cannot_hand_the_invoice_to_someone_else(self):
		self._assign_by_todo("clerk@example.com", "Sales Invoice", "SINV-0001", "friend@example.com")
		self._assert_share_is_authorized()
		self.assertFalse(self.site.share_rows("friend@example.com", "Sales Invoice", "SINV-0001", "read"))
		self.assertFalse(
			self.site.has_permission(
				"Sales Invoice", "submit", "SINV-0001", user="friend@example.com", record=False
			)
		)

	def test_purchase_user_assignment_does_not_add_write_share_or_submit(self):
		# Purchase User has read and nothing else on Purchase Invoice (ERPNext v16.63.0).
		self.assertTrue(
			self.site.has_permission(
				"Purchase Invoice", "read", "PINV-0001", user="buyer@example.com", record=False
			)
		)
		self.assertFalse(
			self.site.has_permission(
				"Purchase Invoice", "write", "PINV-0001", user="buyer@example.com", record=False
			)
		)
		try:
			self.site.assign_to("buyer@example.com", "Purchase Invoice", "PINV-0001", "buyer@example.com")
		except PermissionError:
			pass
		self._assert_share_is_authorized()
		for bit in ("write", "share", "submit"):
			self.assertFalse(self.site.share_rows("buyer@example.com", "Purchase Invoice", "PINV-0001", bit))
			self.assertFalse(
				self.site.has_permission(
					"Purchase Invoice", bit, "PINV-0001", user="buyer@example.com", record=False
				)
			)

	def test_reviewer_share_does_not_gain_write_or_submit_when_the_save_fills_them_in(self):
		# Read and share are already held. Write and submit are not. The DocShare
		# before_save hook runs inside the same save that creates the share.
		self._assign_by_todo("reviewer@example.com", "Sales Invoice", "SINV-0001", "reviewer@example.com")
		self._assert_share_is_authorized()
		for bit in ("write", "submit"):
			self.assertFalse(self.site.share_rows("reviewer@example.com", "Sales Invoice", "SINV-0001", bit))
		with self.assertRaises(PermissionError):
			self.site.submit_doc("reviewer@example.com", "Sales Invoice", "SINV-0001")

	def test_manager_assignment_shares_only_the_checked_document(self):
		self.site.swap_after_check = ("Sales Invoice", "SINV-0001", "SINV-0002")
		self.site.post_resource(
			"manager@example.com",
			"ToDo",
			self._todo("Sales Invoice", "SINV-0001", "clerk@example.com"),
		)
		self._assert_share_is_authorized()
		row = self.site.share_rows("clerk@example.com", "Sales Invoice", "SINV-0001", "read")
		self.assertTrue(row)
		for bit in SHARE_BITS:
			self.assertTrue(self.site.share_rows("clerk@example.com", "Sales Invoice", "SINV-0001", bit))
		self.assertFalse(
			any(row["share_name"] == "SINV-0002" for row in self.site.share_writes),
			"a check of SINV-0001 must not share SINV-0002",
		)
		self.assertEqual(self.site.docs[("ToDo", self._todo_name())]["reference_name"], "SINV-0001")

	def _todo_name(self):
		for (doctype, name), _row in self.site.docs.items():
			if doctype == "ToDo":
				return name
		self.fail("todo was not stored")

	def test_guest_closed_missing_and_disabled_sharing_do_not_share(self):
		with self.assertRaises(PermissionError):
			self.site.post_resource(
				"Guest",
				"ToDo",
				self._todo("Sales Invoice", "SINV-0001", "clerk@example.com"),
			)
		self.assertFalse(self.site.share_writes)
		self.site.post_resource(
			"clerk@example.com",
			"ToDo",
			self._todo("Sales Invoice", "SINV-0001", "clerk@example.com", status="Closed"),
		)
		self.assertFalse(self.site.share_writes)
		with self.assertRaises(LinkValidationError):
			self.site.post_resource(
				"clerk@example.com",
				"ToDo",
				self._todo("Sales Invoice", "SINV-MISSING", "clerk@example.com"),
			)
		self.assertFalse(self.site.share_rows("clerk@example.com", "Sales Invoice", "SINV-MISSING", "read"))
		self.site.settings["disable_document_sharing"] = 1
		self.site.post_resource(
			"manager@example.com",
			"ToDo",
			self._todo("Sales Invoice", "SINV-0001", "clerk@example.com"),
		)
		self.assertFalse(self.site.share_rows("clerk@example.com", "Sales Invoice", "SINV-0001", "read"))

	def test_assign_to_refuses_a_document_the_caller_cannot_read(self):
		with self.assertRaises(PermissionError):
			self.site.assign_to("clerk@example.com", "Payment Entry", "PE-0001", "clerk@example.com")
		self.assertFalse(self.site.share_writes)
		self.assertFalse(any(doctype == "ToDo" for doctype, _name in self.site.docs))

	def test_note_assignment_does_not_grant_submit(self):
		for bit in ("read", "write", "share"):
			self.site.metas["Note"].permissions.append({"role": "Accounts Manager", "permlevel": 0, bit: 1})
		self.site.post_resource(
			"manager@example.com",
			"ToDo",
			self._todo("Note", "NOTE-1", "clerk@example.com"),
		)
		self._assert_share_is_authorized()
		self.assertTrue(self.site.share_rows("clerk@example.com", "Note", "NOTE-1", "write"))
		self.assertFalse(self.site.share_rows("clerk@example.com", "Note", "NOTE-1", "submit"))


if __name__ == "__main__":
	unittest.main()
