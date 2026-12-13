# Copyright (c) 2025, ERPGulf.com and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class CheckinAppSetting(Document):
	def validate(self):
		from employee_app.auth_core import service_user_problem

		if self.user and (problem := service_user_problem(self.user)):
			frappe.throw(problem)
