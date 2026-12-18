# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Role sets used across desk APIs and the apps screen."""

from __future__ import annotations

from collections.abc import Iterable

APP_ACCESS_ROLES = frozenset({"System Manager", "Accounts Manager", "Accounts User"})

ACCOUNTS_STAFF_ROLES = APP_ACCESS_ROLES

ACCOUNTS_MANAGER_ROLES = frozenset({"System Manager", "Accounts Manager"})


def may_open_app(roles: Iterable[str]) -> bool:
	return bool(APP_ACCESS_ROLES.intersection(roles))


def has_accounts_staff_role(roles: Iterable[str]) -> bool:
	return bool(ACCOUNTS_STAFF_ROLES.intersection(roles))


def has_accounts_manager_role(roles: Iterable[str]) -> bool:
	return bool(ACCOUNTS_MANAGER_ROLES.intersection(roles))