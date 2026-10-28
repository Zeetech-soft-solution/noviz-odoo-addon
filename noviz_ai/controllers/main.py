from odoo import http
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import request

from ..services import relay
from ..services.dispatcher import CallSpecError, resolve_record


class NovizAIController(http.Controller):
    """Routes the chat page calls. Each runs as the signed-in user; the
    relay loop and every data call happen inside these requests."""

    @http.route("/noviz_ai/status", type="jsonrpc", auth="user")
    def status(self):
        return {
            "configured": relay.is_configured(request.env),
            "is_admin": request.env.user.has_group("base.group_system"),
            "user_name": request.env.user.name,
        }

    @http.route("/noviz_ai/chat_menu", type="jsonrpc", auth="user")
    def chat_menu(self):
        return relay.chat_menu(request.env)

    @http.route("/noviz_ai/send", type="jsonrpc", auth="user")
    def send(self, prompt, previous_turn_id=None, can_continue=False):
        if not prompt or not prompt.strip():
            raise UserError("Please type a question.")
        return relay.send_message(request.env, request.session, prompt.strip(), previous_turn_id, can_continue)

    @http.route("/noviz_ai/next_page", type="jsonrpc", auth="user")
    def next_page(self, tool, args=None, can_continue=False):
        return relay.next_page(request.env, request.session, tool, args, can_continue)

    @http.route("/noviz_ai/continue", type="jsonrpc", auth="user")
    def continue_turn(self, turn_id):
        """The next stretch of a long question (the page calls this while the
        answer is {"status": "working"})."""
        return relay.continue_turn(request.env, request.session, turn_id)

    @http.route("/noviz_ai/resolve", type="jsonrpc", auth="user")
    def resolve(self, model, reference):
        """The database id of a record named in an answer, for "Open in Odoo"."""
        if model not in request.env:
            return False
        try:
            record = resolve_record(request.env[model], reference)
            record.check_access("read")
        except (MissingError, AccessError, CallSpecError):
            return False
        return record.id
