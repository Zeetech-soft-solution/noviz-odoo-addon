# Noviz AI Agent for Odoo

Odoo module `noviz_ai` (Odoo 20): a governed AI agent inside Odoo. Users ask in their own words; the
agent reads and analyses their Odoo data and creates or updates records, always through the Odoo ORM
as the signed-in user, so Odoo's own access rights, record rules and validations decide what happens.

```
Noviz AI chat (Odoo client action)  ->  /noviz_ai/send  ->  Noviz AI relay (odoo-platform)
                                         <- call spec {kind, model, filters, fields, values}
           services/dispatcher.py runs it with the ORM as the user, posts the result back, until the final answer
```

## Layout

| Path | Contents |
|------|----------|
| `noviz_ai/services/dispatcher.py` | Runs a call spec (get_list, get_doc, create_doc, update_doc) through the ORM; names on many-to-one fields resolved to records; Odoo refusals returned to the agent |
| `noviz_ai/services/relay.py` | The relay round trip (turn, continue, next page) |
| `noviz_ai/controllers/main.py` | JSON routes for the chat page |
| `noviz_ai/static/src/chat/` | The chat screen (same look as the ERPNext and Business Central chat) |
| `noviz_ai/models/res_config_settings.py` | Settings > Noviz AI: key and relay address |

## Install

1. Put `noviz_ai` in an addons path and install **Noviz AI Agent** from Apps.
2. Settings > Noviz AI: paste the key from https://noviz.in.
3. Open **Noviz AI** from the main menu.

License: LGPL-3. Support: support@noviz.in.
