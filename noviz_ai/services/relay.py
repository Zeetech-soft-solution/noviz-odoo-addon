# The relay round trip: start a turn, run each data call the relay asks
# for (dispatcher.py, as the signed-in user), post the result back, and
# return the final answer to the chat page.
import requests

from odoo.exceptions import UserError

from .dispatcher import safe_execute

DEFAULT_RELAY_URL = "https://noviz.in/odoo-api"
PARAM_RELAY_URL = "noviz_ai.relay_base_url"
PARAM_API_KEY = "noviz_ai.api_key"
REQUEST_TIMEOUT_SECONDS = 120
MAX_ROUND_TRIPS = 25
CAPABILITIES = []
KEY_URL = "https://noviz.in/pricing.html"


def relay_settings(env):
    params = env["ir.config_parameter"].sudo()
    base_url = (params.get_param(PARAM_RELAY_URL) or DEFAULT_RELAY_URL).rstrip("/")
    api_key = params.get_param(PARAM_API_KEY) or ""
    return base_url, api_key


def is_configured(env):
    return bool(relay_settings(env)[1])


def _identity(env):
    user = env.user
    groups = user.all_group_ids if "all_group_ids" in user._fields else user.groups_id
    return {
        "frappe_user": user.login,
        "frappe_roles": groups.mapped("full_name"),
        "capabilities": CAPABILITIES,
    }


def _post(session, url, body, api_key):
    try:
        response = session.post(
            url, json=body, timeout=REQUEST_TIMEOUT_SECONDS,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
    except requests.exceptions.RequestException as e:
        raise UserError(f"Noviz AI could not reach the relay server ({e}). Check the relay address in Settings, or try again shortly.")
    if response.status_code == 401:
        raise UserError(
            "Noviz AI's key needs to be activated: it may be invalid, revoked, or the subscription may have lapsed. "
            f"Ask your administrator to check Settings > Noviz AI, or get a key at {KEY_URL}."
        )
    if response.status_code == 402:
        raise UserError(response.json().get(
            "error", "Noviz AI's usage budget has been used up. It resumes automatically at the next reset."
        ))
    if response.status_code >= 400:
        try:
            message = response.json().get("error")
        except ValueError:
            message = None
        raise UserError(message or f"The relay answered with an error ({response.status_code}).")
    return response.json()


def _drive(env, session, base_url, api_key, result):
    round_trips = 0
    while result.get("status") == "fetch":
        round_trips += 1
        if round_trips > MAX_ROUND_TRIPS:
            raise UserError(f"Noviz AI: this question needed more than {MAX_ROUND_TRIPS} data fetches, so it was stopped.")
        data = safe_execute(env, result["request"])
        result = _post(session, f"{base_url}/v1/agent/turn/continue", {"turnId": result["turnId"], "result": data}, api_key)
    return result


def _require_key(env):
    base_url, api_key = relay_settings(env)
    if not api_key:
        raise UserError(
            "No Noviz AI key is configured for this database yet. Ask your administrator to get a key at "
            f"{KEY_URL} and enter it under Settings > Noviz AI."
        )
    return base_url, api_key


def send_message(env, prompt, previous_turn_id=None):
    base_url, api_key = _require_key(env)
    body = {"prompt": prompt, "previous_turn_id": previous_turn_id, **_identity(env)}
    with requests.Session() as session:
        result = _post(session, f"{base_url}/v1/agent/turn", body, api_key)
        return _drive(env, session, base_url, api_key, result)


def next_page(env, tool, args):
    base_url, api_key = _require_key(env)
    body = {"tool": tool, "args": args or {}, **_identity(env)}
    with requests.Session() as session:
        result = _post(session, f"{base_url}/v1/agent/turn/next-page", body, api_key)
        return _drive(env, session, base_url, api_key, result)
