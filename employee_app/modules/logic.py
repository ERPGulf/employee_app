import frappe

DEFAULT_MODULES = ("attendance", "hr")


def get_modules_for_user():
    rows = frappe.get_cached_doc("Checkin App Setting").get("modules")
    if not rows:
        return [{"key": key, "enabled": True, "settings": {}} for key in DEFAULT_MODULES]

    roles = frappe.get_roles()
    modules = []
    for row in rows:
        if not row.enabled:
            continue
        if row.role and row.role not in roles:
            continue
        modules.append({
            "key": row.module_key,
            "enabled": True,
            "settings": frappe.parse_json(row.settings or "{}"),
        })
    return modules

def get_company_name():
    settings = frappe.get_cached_doc("Checkin App Setting")
    if settings.get("company_display_name"):
        return settings.get("company_display_name")
    company = settings.get("company")
    if not company:
        return ""
    return frappe.get_cached_value("Company", company, "company_name") or company


def get_minimum_version(platform):
    settings = frappe.get_cached_doc("Checkin App Setting")
    if platform == "ios":
        return settings.get("minimum_version_ios") or ""
    if platform == "android":
        return settings.get("minimum_version_android") or ""
    return ""