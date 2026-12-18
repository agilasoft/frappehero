# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

import unittest

from frappehero.roles import may_open_app


class TestRoles(unittest.TestCase):
	def test_accounts_user_may_open_app(self):
		self.assertTrue(may_open_app(["Accounts User"]))
		self.assertTrue(may_open_app(["System Manager", "Sales User"]))
		self.assertFalse(may_open_app(["Sales User", "Employee"]))
		self.assertFalse(may_open_app([]))