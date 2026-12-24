import frappe

from employee_app.auth_core import json_reply, log_failure
from employee_app.modules.logic import get_modules_for_user


class ApiError(Exception):
    def __init__(self, code, status, message):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message


def error_reply(error):
    body = {"status": "error", "code": error.code, "message": error.message}
    return json_reply(body, error.status)


def server_error_reply(where):
    body = {
        "status": "error",
        "code": "SERVER_ERROR",
        "message": "Something went wrong",
        "ref": log_failure(where),
    }
    return json_reply(body, 500)


def current_employee():
    employees = frappe.get_all(
        "Employee",
        filters={"user_id": frappe.session.user, "status": "Active"},
        pluck="name",
    )
    if len(employees) != 1:
        raise ApiError("NOT_PERMITTED", 403, "Your user is not linked to one active employee")
    return employees[0]


def require_module(key):
    for module in get_modules_for_user():
        if module["key"] == key:
            return module
    raise ApiError("MODULE_OFF", 403, "This module is not available to you")