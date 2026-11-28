from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from ..services import support


class NovizAISupportController(http.Controller):
    """The chat's Support view: raise a ticket for Noviz support and follow it,
    as the signed-in user (services/support.py calls the relay's /v1/support)."""

    @http.route("/noviz_ai/support/tickets", type="jsonrpc", auth="user")
    def tickets(self):
        return support.tickets(request.env)

    @http.route("/noviz_ai/support/raise", type="jsonrpc", auth="user")
    def raise_ticket(self, subject, description):
        return support.raise_ticket(request.env, subject, description)

    @http.route("/noviz_ai/support/ticket", type="jsonrpc", auth="user")
    def ticket(self, ticket_id):
        return support.ticket(request.env, ticket_id)

    # A picture: multipart form with the fields ticket_id and picture.
    @http.route("/noviz_ai/support/picture/add", type="http", auth="user", methods=["POST"], csrf=True)
    def add_picture(self, ticket_id=None, picture=None, **_kwargs):
        try:
            if not picture:
                raise UserError("Attach one picture (PNG, JPEG or WebP).")
            attachment = support.add_picture(request.env, ticket_id, picture.read(), picture.content_type)
            return request.make_json_response({"attachment": attachment})
        except UserError as e:
            return request.make_json_response({"error": str(e)}, status=400)

    @http.route("/noviz_ai/support/picture", type="http", auth="user", methods=["GET"])
    def picture(self, ticket_id=None, attachment_id=None, **_kwargs):
        try:
            content, content_type = support.picture(request.env, ticket_id, attachment_id)
        except UserError:
            return request.not_found()
        return request.make_response(content, headers=[
            ("Content-Type", content_type),
            ("X-Content-Type-Options", "nosniff"),
            ("Cache-Control", "private, no-store"),
            ("Content-Disposition", "inline"),
        ])
