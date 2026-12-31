import frappe

from employee_app.api_core import ApiError, current_employee, error_reply, server_error_reply
from employee_app.auth_core import auth_event, log_failure
from employee_app.modules.logic import get_company_name, get_minimum_version, get_modules_for_user


@frappe.whitelist(methods=["GET"])
def get_my_modules():
    try:
        current_employee()
        return get_modules_for_user()
    except ApiError as error:
        return error_reply(error)
    except Exception:
        return server_error_reply("get_my_modules")


@frappe.whitelist(methods=["GET"])
def get_app_requirements(platform=None, version=None):
    try:
        auth_event("app_version", platform=str(platform)[:20], version=str(version)[:20])
        return {
            "minimum_version": get_minimum_version(platform),
            "company_name": get_company_name(),
        }
    except Exception:
        log_failure("get_app_requirements")
        return {"minimum_version": "", "company_name": ""}