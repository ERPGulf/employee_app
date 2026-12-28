import frappe

from employee_app.auth_core import json_reply, log_failure
from employee_app.modules.logic import get_modules_for_user


class ApiError(Exception):
    def __init__(self, code, status, message, field=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.field = field


def error_reply(error):
    body = {"status": "error", "code": error.code, "message": error.message}
    if error.field:
        body["field"] = error.field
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


def get_paging(start=0, page_length=20):
    try:
        start = int(start)
        page_length = int(page_length)
    except (TypeError, ValueError):
        raise ApiError("INVALID", 417, "start and page_length must be numbers")
    return max(start, 0), min(max(page_length, 1), 100)


def get_lang(lang=None):
    if lang == "ar":
        return "ar"
    return "en"


def client_id_key(doctype, employee, client_id):
    return f"employee_app:client_id:{doctype}:{employee}:{client_id}"


def find_by_client_id(doctype, employee, client_id):
    if not client_id:
        return None
    name = frappe.cache().get_value(client_id_key(doctype, employee, client_id), expires=True)
    if name and frappe.db.exists(doctype, name):
        return name
    return None


def save_client_id(doctype, employee, client_id, name):
    if client_id:
        key = client_id_key(doctype, employee, client_id)
        frappe.cache().set_value(key, name, expires_in_sec=24 * 60 * 60)