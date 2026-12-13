"""Checkin App Setting > Password: from a plain Data field to an encrypted Password field.

The service user's password now gets a fresh random value that nobody knows: only
master_token reads it, from the encrypted store. Skipped for Administrator and
System Managers (their password is someone's real password): their current value
is only moved into the encrypted store. Change such a service user to a Website
User with no roles.
"""

import secrets

import frappe
from frappe.utils.password import set_encrypted_password, update_password

DOCTYPE = "Checkin App Setting"


def execute():
    row = frappe.db.sql(
        "select value from `tabSingles` where doctype=%s and field='password'", (DOCTYPE,)
    )
    plain = row[0][0] if row else None
    if not plain or set(plain) == {"*"}:
        return  # nothing stored, or already moved

    user = frappe.db.get_single_value(DOCTYPE, "user")
    admin = user == "Administrator" or (user and "System Manager" in frappe.get_roles(user))

    password = plain
    if user and frappe.db.exists("User", user) and not admin:
        password = secrets.token_urlsafe(24)
        update_password(user, password)
        print(f"employee_app: service user {user} now has a random password, stored encrypted")
    else:
        print(f"employee_app: service user {user or '(none)'} kept its password (Administrator, System Manager or missing); moved to encrypted storage")

    set_encrypted_password(DOCTYPE, DOCTYPE, password, "password")
    frappe.db.sql(
        "update `tabSingles` set value=%s where doctype=%s and field='password'", ("*" * 10, DOCTYPE)
    )
    frappe.clear_document_cache(DOCTYPE, DOCTYPE)