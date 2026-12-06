{
    "name": "Noviz AI Agent",
    "version": "20.0.1.6.0",
    "summary": "Governed AI agent that works inside Odoo: finds, analyses, creates and updates records within each user's own access rights",
    "description": """
Noviz AI Agent for Odoo
=======================
An AI agent inside Odoo. Users ask in their own words; the agent reads and
analyses their Odoo data, builds tables and charts, and creates or updates
records such as quotations, customers and vendor bills.

Every action runs through the Odoo ORM as the signed-in user, so Odoo's own
access rights, record rules and validations apply exactly as in the Odoo
interface. The reasoning runs on the Noviz AI relay; it receives only the
results of the calls the agent makes, never database credentials.

Requires a Noviz AI key from https://noviz.in.
""",
    "category": "Productivity",
    "author": "Zeetech Soft Solution",
    "maintainer": "Zeetech Soft Solution",
    "website": "https://noviz.in",
    "support": "support@noviz.in",
    "license": "LGPL-3",
    "depends": ["base", "web", "base_setup"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.access.csv",
        "views/res_config_settings_views.xml",
        "views/policy_document_views.xml",
        "views/chat_user_views.xml",
        "views/noviz_ai_menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "noviz_ai/static/src/chat/support_view.js",
            "noviz_ai/static/src/chat/chat_action.js",
            "noviz_ai/static/src/chat/chat_action.xml",
            "noviz_ai/static/src/chat/chat.css",
        ],
    },
    "images": [
        "static/description/banner.png",
        "static/description/screenshot_receivables.png",
        "static/description/screenshot_quotation_created.png",
        "static/description/screenshot_settings.png",
    ],
    "installable": True,
    "application": True,
}
