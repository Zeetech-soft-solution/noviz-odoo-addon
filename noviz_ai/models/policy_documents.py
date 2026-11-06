# Policy documents: the company's Word (.docx) or PDF documents, each for one
# module or for Common, several per module. Noviz AI keeps them (split into
# passages) and searches them when a task needs the company's policy or
# procedure. Nothing is stored in Odoo: the list is read from Noviz AI each
# time it is opened. The same file name in the same module replaces the
# earlier version.
import base64

from odoo import api, fields, models

from ..services.relay import list_policy_documents, remove_policy_document, upload_policy_document

POLICY_MODULES = [
    ("common", "Common"),
    ("selling", "Sales"),
    ("buying", "Purchase"),
    ("accounting", "Accounting"),
    ("hr", "Employees"),
    ("stock", "Inventory"),
    ("manufacturing", "Manufacturing"),
    ("projects", "Project"),
    ("quality", "Quality"),
    ("support", "Helpdesk"),
    ("assets", "Assets"),
    ("crm", "CRM"),
]


class NovizAIPolicyDocument(models.TransientModel):
    _name = "noviz.ai.policy.document"
    _description = "Noviz AI Policy Document"
    _order = "module, filename"

    document_id = fields.Char(string="Document Id", readonly=True)
    filename = fields.Char(string="Document", readonly=True)
    module = fields.Selection(POLICY_MODULES, readonly=True)
    passages = fields.Integer(readonly=True)
    updated = fields.Char(readonly=True)

    @api.model
    def action_open(self):
        """The company's documents as Noviz AI lists them now."""
        self.search([("create_uid", "=", self.env.uid)]).unlink()
        known = dict(POLICY_MODULES)
        for doc in list_policy_documents(self.env):
            module = doc.get("module") or "common"
            self.create({
                "document_id": doc.get("id"),
                "filename": doc.get("filename"),
                "module": module if module in known else "common",
                "passages": doc.get("passages") or 0,
                "updated": (doc.get("updated_at") or "").replace("T", " ")[:16],
            })
        return {
            "type": "ir.actions.act_window",
            "name": "Policy Documents",
            "res_model": self._name,
            "view_mode": "list",
            "domain": [("create_uid", "=", self.env.uid)],
            "target": "current",
        }

    def action_remove(self):
        for doc in self:
            remove_policy_document(self.env, doc.document_id)
        return self.action_open()

    @api.model
    def action_upload(self):
        return {
            "type": "ir.actions.act_window",
            "name": "Upload Policy Document",
            "res_model": "noviz.ai.policy.document.upload",
            "view_mode": "form",
            "target": "new",
        }


class NovizAIPolicyDocumentUpload(models.TransientModel):
    _name = "noviz.ai.policy.document.upload"
    _description = "Upload a Noviz AI Policy Document"

    file = fields.Binary(string="Document", required=True, help="A Word (.docx) or PDF document.")
    filename = fields.Char()
    module = fields.Selection(POLICY_MODULES, required=True, default="common")

    def action_upload(self):
        self.ensure_one()
        # Odoo 20 gives a BinaryValue (raw bytes in .content); earlier versions base64 text.
        content = self.file.content if hasattr(self.file, "content") else base64.b64decode(self.file)
        upload_policy_document(self.env, self.filename or "document.pdf", content, self.module)
        return self.env["noviz.ai.policy.document"].action_open()
