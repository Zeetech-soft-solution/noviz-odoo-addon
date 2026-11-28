# Support tickets for Noviz support, raised from the chat's Support view.
#
# The relay's /v1/support passes them on to Noviz support: the same calls as in
# every Noviz AI app. This module sends the database's Noviz AI key, the
# signed-in Odoo user (X-ERP-User, as every question names its user) and their
# name; the relay files the ticket under the company the key belongs to. A
# refusal is shown in the relay's own words. Nothing is kept in Odoo.
from urllib.parse import quote

import requests

from odoo.exceptions import UserError

from .relay import relay_settings

PICTURE_TYPES = ("image/png", "image/jpeg", "image/webp")
PICTURE_MAX_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = 30


def _call(env, method, path, json_body=None, data=None, content_type=None, raw=False):
    base_url, api_key = relay_settings(env)
    if not api_key:
        raise UserError("Noviz AI has no key yet. Ask your administrator to enter it in Settings > Noviz AI.")
    user = env.user
    headers = {
        "Authorization": f"Bearer {api_key}",
        "X-ERP-User": user.login,
        "X-ERP-User-Name": quote(user.name or user.login, safe=" @.-_"),
    }
    if content_type:
        headers["Content-Type"] = content_type
    try:
        response = requests.request(method, f"{base_url}/v1/support{path}", json=json_body, data=data, headers=headers, timeout=TIMEOUT_SECONDS)
    except requests.exceptions.RequestException:
        raise UserError("Noviz support could not be reached just now. Please try again.")
    if response.status_code >= 400:
        message = None
        try:
            error = response.json().get("error")
            message = error.get("message") if isinstance(error, dict) else error
        except ValueError:
            pass
        raise UserError(message or "Noviz support could not take this request.")
    return response if raw else response.json()


def _id(value, what="ticket"):
    value = (value or "").strip()
    if len(value) != 36 or value.count("-") != 4:
        raise UserError(f"No such {what}.")
    return value


def tickets(env):
    """The signed-in user's tickets, newest first."""
    return _call(env, "GET", "/tickets").get("tickets", [])


def raise_ticket(env, subject, description):
    """A new ticket; pictures are added one by one with add_picture."""
    return _call(env, "POST", "/tickets", json_body={"subject": subject or "", "description": description or ""}).get("ticket")


def ticket(env, ticket_id):
    """One ticket with its pictures, status and Noviz support's solution."""
    return _call(env, "GET", f"/tickets/{_id(ticket_id)}").get("ticket")


def add_picture(env, ticket_id, content, content_type):
    """One picture (PNG, JPEG or WebP, 5 MB at most)."""
    content_type = (content_type or "").split(";")[0].strip()
    if content_type not in PICTURE_TYPES:
        raise UserError("Only pictures can be attached (PNG, JPEG or WebP).")
    if not content or len(content) > PICTURE_MAX_BYTES:
        raise UserError("The picture is empty or too large (5 MB at most).")
    return _call(env, "POST", f"/tickets/{_id(ticket_id)}/attachments", data=content, content_type=content_type).get("attachment")


def picture(env, ticket_id, attachment_id):
    """One picture of the user's ticket: (bytes, content type)."""
    response = _call(env, "GET", f"/tickets/{_id(ticket_id)}/attachments/{_id(attachment_id, 'picture')}", raw=True)
    content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip()
    if content_type not in PICTURE_TYPES:
        raise UserError("No such picture.")
    return response.content, content_type
