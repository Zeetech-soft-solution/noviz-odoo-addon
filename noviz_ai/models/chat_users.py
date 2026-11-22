# Noviz AI Users: the Odoo users who may use Noviz AI. The administrator keeps
# the list (Settings > Noviz AI > Noviz AI Users); every change sends the full
# list to Noviz AI, which from then on refuses a question from anyone not on
# it, up to the users the subscription allows. A list Noviz AI refuses is not
# saved (the UserError rolls the change back). What a user may read or change
# still follows their own Odoo access rights.
from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..services.relay import send_chat_users


class NovizAIUser(models.Model):
    _name = "noviz.ai.user"
    _description = "Noviz AI User"
    _order = "id"

    user_id = fields.Many2one("res.users", string="User", required=True, ondelete="cascade")
    login = fields.Char(related="user_id.login", string="Login")

    @api.constrains("user_id")
    def _check_once(self):
        for row in self:
            if self.search_count([("user_id", "=", row.user_id.id)]) > 1:
                raise ValidationError(f"{row.user_id.name} is already on the Noviz AI users list.")

    def _send(self):
        send_chat_users(self.env, self.sudo().search([]).mapped("user_id.login"))

    @api.model_create_multi
    def create(self, vals_list):
        rows = super().create(vals_list)
        rows._send()
        return rows

    def write(self, vals):
        result = super().write(vals)
        if "user_id" in vals:
            self._send()
        return result

    def unlink(self):
        result = super().unlink()
        self.env["noviz.ai.user"]._send()
        return result

    @api.model
    def action_open(self):
        return {
            "type": "ir.actions.act_window",
            "name": "Noviz AI Users",
            "res_model": self._name,
            "view_mode": "list",
            "target": "current",
        }
