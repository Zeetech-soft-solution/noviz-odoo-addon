# The relay round trip: start a turn, run each data call the relay asks
# for (dispatcher.py, as the signed-in user), post the result back, and
# return the final answer to the chat page.
import json
import threading
import time
from contextlib import contextmanager

import requests

from odoo.exceptions import UserError

from .dispatcher import safe_execute

DEFAULT_RELAY_URL = "https://noviz.in/odoo-api"
PARAM_RELAY_URL = "noviz_ai.relay_base_url"
PARAM_API_KEY = "noviz_ai.api_key"
REQUEST_TIMEOUT_SECONDS = 120
MAX_ROUND_TRIPS = 25
# Work one web request does before handing back to the chat page, so a long
# question never reaches the server's request time limit: past this many
# seconds the loop keeps its place in the user's session and returns
# {"status": "working"}; the page then calls /noviz_ai/continue.
WORK_SECONDS_PER_REQUEST = 40
PAUSED_TURN_TTL_SECONDS = 600
PAUSED_TURNS_KEY = "noviz_ai_paused_turns"
# A record's chatter and attachments read, a Log note added, and a file sent
# with the chat's "Attach a file" attached (activity.py); grouped figures
# computed by Odoo itself (aggregate.py: native_aggregate, and every group in
# one answer: aggregate_all_groups); a link's record id beside its name (link_ids); several reads in one round trip (batch).
# A create or update shown as a form from Odoo's own form view (forms.py: form).
CAPABILITIES = ["document_activity", "document_comment", "document_attach", "native_aggregate", "aggregate_all_groups", "batch", "form", "link_ids"]
# Files the chat sends with "Attach a file": what the relay reads (as a scan).
SCAN_TYPES = ("application/pdf", "image/jpeg", "image/png", "image/webp")
SCAN_MAX_BYTES = 5 * 1024 * 1024
KEY_URL = "https://noviz.in/pricing.html"


def relay_settings(env):
    params = env["ir.config_parameter"].sudo()
    base_url = (params.get_str(PARAM_RELAY_URL) or DEFAULT_RELAY_URL).rstrip("/")
    api_key = params.get_str(PARAM_API_KEY) or ""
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


# One connection to the relay per worker thread, kept between messages: a
# new one costs DNS, TCP and TLS before the first byte, a kept one a few
# milliseconds (measured with the ERPNext app, 2 Nov 2026). Per thread because
# a requests.Session is not thread-safe. A call is retried only when the
# connection fails before anything was sent, so a continue is never sent twice.
_relay_sessions = threading.local()


@contextmanager
def _relay_session():
    session = getattr(_relay_sessions, "session", None)
    if session is None:
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        session = requests.Session()
        adapter = HTTPAdapter(max_retries=Retry(total=1, connect=1, read=0, redirect=0, status=0, other=0))
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _relay_sessions.session = session
    yield session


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


def _drive(env, session, base_url, api_key, result, store, round_trips=0, can_pause=False):
    """Run the relay's data calls until the answer is final, at most
    WORK_SECONDS_PER_REQUEST per request. `store` is the user's web session:
    a paused turn waits there for /noviz_ai/continue, with its round-trip
    count, so MAX_ROUND_TRIPS still bounds the whole question. Only a chat
    page that sent can_continue pauses: a page still open from an earlier
    version gets the whole question in one request."""
    deadline = time.monotonic() + WORK_SECONDS_PER_REQUEST
    fetched_here = 0
    while result.get("status") == "fetch":
        if round_trips >= MAX_ROUND_TRIPS:
            raise UserError(f"Noviz AI: this question needed more than {MAX_ROUND_TRIPS} data fetches, so it was stopped.")
        # Every request runs at least one fetch, so a turn always moves on.
        if can_pause and fetched_here and time.monotonic() >= deadline:
            now = time.time()
            paused = {k: v for k, v in (store.get(PAUSED_TURNS_KEY) or {}).items() if now - v["at"] < PAUSED_TURN_TTL_SECONDS}
            paused[result["turnId"]] = {"result": result, "round_trips": round_trips, "at": now}
            store[PAUSED_TURNS_KEY] = paused
            return {"status": "working", "turnId": result["turnId"]}
        round_trips += 1
        fetched_here += 1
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


def chat_menu(env):
    """The chat's + menu items (Approvals, Mail, ...) from the relay: each with
    its prompt where this database's ERP answers it, else its empty answer
    ("No emails."). Empty when there is no key or the relay cannot say."""
    base_url, api_key = relay_settings(env)
    if not api_key:
        return []
    try:
        response = requests.get(f"{base_url}/v1/agent/chat-menu", headers={"Authorization": f"Bearer {api_key}"}, timeout=15)
        if response.ok:
            items = response.json().get("items")
            return items if isinstance(items, list) else []
    except (requests.exceptions.RequestException, ValueError):
        pass
    return []


def send_message(env, store, prompt, previous_turn_id=None, can_continue=False):
    base_url, api_key = _require_key(env)
    # The user's current company, as the ERPNext app and QuickBooks send it: the
    # relay otherwise names the Noviz AI account as the company.
    body = {"prompt": prompt, "previous_turn_id": previous_turn_id, **_identity(env), "company_name": env.company.name or ""}
    with _relay_session() as session:
        result = _post(session, f"{base_url}/v1/agent/turn", body, api_key)
        return _drive(env, session, base_url, api_key, result, store, can_pause=bool(can_continue))


def scan(env, store, content, file_name, mimetype, note="", previous_turn_id=None, can_continue=False):
    """A file the user sent with "Attach a file", and their note: the relay
    reads it (as a scanned document) and the AI decides from the note; the
    file is kept here for attaching to a record (activity.hold_file), the
    relay gets only its token and name."""
    from .activity import hold_file

    mimetype = (mimetype or "").split(";")[0].strip().lower()
    if mimetype not in SCAN_TYPES:
        raise UserError("Attach a PDF or a picture (JPEG, PNG or WebP).")
    if not content or len(content) > SCAN_MAX_BYTES:
        raise UserError("The file is empty or larger than 5 MB.")
    base_url, api_key = _require_key(env)
    file_name = (file_name or "attachment").replace("/", "").replace("\\", "")[:120]
    token = hold_file(env, content, file_name, mimetype)
    identity = _identity(env)
    with _relay_session() as session:
        try:
            response = session.post(
                f"{base_url}/v1/agent/scan",
                files={"image": (file_name, content, mimetype)},
                data={
                    "frappe_user": identity["frappe_user"],
                    "frappe_roles": json.dumps(identity["frappe_roles"]),
                    "capabilities": json.dumps(CAPABILITIES),
                    "previous_turn_id": previous_turn_id or "",
                    "note": (note or "")[:500],
                    "held_file": token,
                    "held_file_name": file_name,
                },
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.exceptions.RequestException as e:
            raise UserError(f"Noviz AI could not reach the relay server ({e}). Check the relay address in Settings, or try again shortly.")
        if response.status_code >= 400:
            try:
                message = response.json().get("error")
            except ValueError:
                message = None
            raise UserError(message or f"The relay answered with an error ({response.status_code}).")
        return _drive(env, session, base_url, api_key, response.json(), store, can_pause=can_continue)


def next_page(env, store, tool, args, can_continue=False):
    base_url, api_key = _require_key(env)
    body = {"tool": tool, "args": args or {}, **_identity(env)}
    with _relay_session() as session:
        result = _post(session, f"{base_url}/v1/agent/turn/next-page", body, api_key)
        return _drive(env, session, base_url, api_key, result, store, can_pause=bool(can_continue))


def continue_turn(env, store, turn_id):
    """The next stretch of a question that returned {"status": "working"}."""
    paused = dict(store.get(PAUSED_TURNS_KEY) or {})
    state = paused.pop(turn_id, None)
    store[PAUSED_TURNS_KEY] = paused
    if not state or time.time() - state["at"] >= PAUSED_TURN_TTL_SECONDS:
        raise UserError("This answer took too long to continue. Please ask again.")
    base_url, api_key = _require_key(env)
    with _relay_session() as session:
        return _drive(env, session, base_url, api_key, state["result"], store, state["round_trips"], can_pause=True)


# Policy documents: the company's Word / PDF documents per module or Common,
# kept and searched by Noviz AI (relay /v1/agent/knowledge/documents).
POLICY_DOCUMENTS_PATH = "/v1/agent/knowledge/documents"


def _relay_error(response):
    try:
        return response.json().get("error") or response.text[:250]
    except ValueError:
        return response.text[:250]


def list_policy_documents(env):
    base_url, api_key = _require_key(env)
    try:
        response = requests.get(f"{base_url}{POLICY_DOCUMENTS_PATH}", headers={"Authorization": f"Bearer {api_key}"}, timeout=30)
    except requests.exceptions.RequestException as e:
        raise UserError(f"Noviz AI could not be reached ({e}).")
    if not response.ok:
        raise UserError(_relay_error(response))
    return response.json().get("documents") or []


def upload_policy_document(env, filename, content, module):
    base_url, api_key = _require_key(env)
    try:
        response = requests.post(
            f"{base_url}{POLICY_DOCUMENTS_PATH}",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"module": module or "common", "erp_user": env.user.login},
            files={"file": (filename, content, "application/octet-stream")},
            timeout=300,
        )
    except requests.exceptions.RequestException as e:
        raise UserError(f"Noviz AI could not be reached ({e}).")
    if not response.ok:
        raise UserError(f"{filename} could not be uploaded: {_relay_error(response)}")
    return response.json()


def remove_policy_document(env, document_id):
    base_url, api_key = _require_key(env)
    try:
        response = requests.delete(f"{base_url}{POLICY_DOCUMENTS_PATH}/{document_id}", headers={"Authorization": f"Bearer {api_key}"}, timeout=30)
    except requests.exceptions.RequestException as e:
        raise UserError(f"Noviz AI could not be reached ({e}).")
    if not response.ok:
        raise UserError(_relay_error(response))


# Noviz AI Users: which Odoo users may use Noviz AI (relay /v1/agent/users).
USERS_PATH = "/v1/agent/users"


def send_chat_users(env, logins):
    """Sends the full list (Odoo logins, as each question names its user) with
    the administrator who saved it. From the first send on, the relay refuses
    a question from a user not on the list. A list longer than the
    subscription allows is refused: the UserError carries the relay's message
    and Odoo saves nothing."""
    base_url, api_key = _require_key(env)
    try:
        response = requests.post(
            f"{base_url}{USERS_PATH}",
            json={"users": logins, "admin_user": env.user.login},
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=30,
        )
    except requests.exceptions.RequestException as e:
        raise UserError(f"The Noviz AI users could not be saved: Noviz AI could not be reached ({e}).")
    if response.status_code == 401:
        raise UserError("The Noviz AI users could not be saved: Noviz AI did not accept the key in Settings > Noviz AI.")
    if not response.ok:
        raise UserError(_relay_error(response))
