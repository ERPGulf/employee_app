import frappe

from employee_app.api_core import ApiError, current_employee, error_reply, server_error_reply
from employee_app.modules.logic import get_modules_for_user


@frappe.whitelist(methods=["GET"])
def get_my_modules():
    try:
        current_employee()
        return get_modules_for_user()
    except ApiError as error:
        return error_reply(error)
    except Exception:
        return server_error_reply("get_my_modules")
