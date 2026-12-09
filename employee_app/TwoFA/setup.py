# Copyright (c) 2026, ERPGulf.com
"""Site setup for two-factor sign-in, run from hooks.py (after_install, after_migrate)."""

from urllib.parse import urlparse

import frappe

DEFAULT_ISSUER = "Frappe Framework"


def site_issuer() -> str | None:
	"""The site address as an OTP issuer, always with the port: "<host>_<port>".
	Only from host_name in site_config.json; None when it is not set.
	No port in host_name means the default: 443 for https, 80 for http."""
	host_name = frappe.conf.get("host_name")
	if not host_name:
		return None
	url = urlparse(host_name if "://" in host_name else "https://" + host_name)
	port = url.port or (80 if url.scheme == "http" else 443)
	return f"{url.hostname}_{port}"


def enable_two_factor():
	"""Under High or Maximum, switch two-factor sign-in on with method OTP App.
	Safe to run on every migrate."""
	from employee_app.TwoFA.policy import POLICY_STANDARD, get_policy

	if get_policy() == POLICY_STANDARD:
		return
	if not frappe.db.get_single_value("System Settings", "enable_two_factor_auth"):
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
		print("employee_app: two-factor sign-in switched on (policy: " + get_policy() + ")")
	if frappe.db.get_single_value("System Settings", "two_factor_method") != "OTP App":
		frappe.db.set_single_value("System Settings", "two_factor_method", "OTP App")


def after_install():
	set_otp_issuer()
	enable_two_factor()


def set_otp_issuer():
	"""Set System Settings > OTP Issuer Name to the site address, unless someone already
	chose a name. Safe to run on every migrate."""
	current = frappe.db.get_single_value("System Settings", "otp_issuer_name")
	if current and current != DEFAULT_ISSUER:
		return
	issuer = site_issuer()
	if not issuer:
		print("employee_app: host_name is not set in site_config.json, so OTP Issuer Name was left unchanged")
		return
	frappe.db.set_single_value("System Settings", "otp_issuer_name", issuer)
	print(f"employee_app: OTP Issuer Name set to {issuer}")