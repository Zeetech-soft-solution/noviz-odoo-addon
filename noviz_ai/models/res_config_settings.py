from odoo import fields, models

from ..services.relay import DEFAULT_RELAY_URL, PARAM_API_KEY, PARAM_RELAY_URL


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    noviz_ai_relay_base_url = fields.Char(
        string="Relay address",
        config_parameter=PARAM_RELAY_URL,
        default=DEFAULT_RELAY_URL,
    )
    noviz_ai_api_key = fields.Char(
        string="Noviz AI key",
        config_parameter=PARAM_API_KEY,
        groups="base.group_system",
    )

    def action_noviz_ai_policy_documents(self):
        return self.env["noviz.ai.policy.document"].action_open()

    def action_noviz_ai_users(self):
        return self.env["noviz.ai.user"].action_open()
