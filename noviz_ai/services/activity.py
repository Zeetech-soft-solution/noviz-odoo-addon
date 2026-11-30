# A record's chatter and attachments, and adding a note to it (call kinds
# get_activity, get_attachment, add_comment; the relay's
# modules/documentActivity). Only Odoo's own ORM, as the signed-in user, so
# Odoo's access rights and record rules apply exactly as in the chatter:
#   - get_activity: the record's messages (mail.message), their field tracking
#     (mail.tracking.value, labelled with Odoo's field descriptions) and its
#     attachments (ir.attachment), in the same shape the ERPNext app answers
#     (the relay reads that one shape).
#   - get_attachment: one ir.attachment of that record, its content.
#   - add_comment: a "Log note" on the record (message_post, note subtype):
#     internal, it sends no email to the record's followers.
#   - attach_file: a file the user sent with the chat's "Attach a file" (kept
#     as an ir.attachment of nothing yet, for that user only), linked to the
#     record the way Odoo's paperclip does (Odoo checks the user may write it).
# Nothing here reads or shapes the answer: the relay does.
import base64
import json
import secrets

from markupsafe import Markup

from odoo import fields

from .dispatcher import CallSpecError, resolve_record

# Largest attachment returned (base64 in the relay's 5 MB answer limit).
MAX_ATTACHMENT_BYTES = 3_500_000
# Messages read from one record's chatter, newest first.
MAX_MESSAGES = 200


def _record(env, spec, kind):
    for field in ("doctype", "name"):
        if not spec.get(field):
            raise CallSpecError(f'A "{kind}" call needs "{field}".')
    model_name = spec["doctype"]
    if model_name not in env:
        raise CallSpecError(f'Odoo has no model "{model_name}" in this database (the app that provides it may not be installed).')
    record = resolve_record(env[model_name], spec["name"])
    record.check_access("read")
    return record


def _when(value):
    return fields.Datetime.to_string(value) if value else None


def _tracking_value(tracking, side):
    # The value Odoo kept for one side ("old" / "new") of a field change, whatever its type.
    for kind in ("char", "integer", "float", "datetime", "text"):
        name = f"{side}_value_{kind}"
        if name in tracking._fields:
            value = tracking[name]
            if value not in (False, None, ""):
                return _when(value) if kind == "datetime" else value
    return None


def get_activity(env, spec):
    record = _record(env, spec, "get_activity")
    comments, workflow, versions, emails, attachment_logs = [], [], [], [], []
    labels = {name: field.string for name, field in record._fields.items() if field.string}
    # Field changes are kept by Odoo's field tracking (its own module since Odoo 20,
    # mail_tracking), readable only by administrators: read as the chatter does,
    # with elevated rights, then only the fields this user may read
    # (mail.tracking.value._filter_has_field_access).
    tracked = "mail.tracking.value" in env and "tracking_value_ids" in env["mail.message"]._fields
    if "mail.message" in env and "message_ids" in record._fields:
        messages = env["mail.message"].search([("model", "=", record._name), ("res_id", "=", record.id)], order="date desc, id desc", limit=MAX_MESSAGES)
        for message in messages:
            who = message.author_id.name or message.create_uid.name or message.email_from or None
            when = _when(message.date)
            body = str(message.body or "")
            changed = []
            trackings = message.sudo().tracking_value_ids if tracked else env["mail.message"].browse()
            if tracked and hasattr(trackings, "_filter_has_field_access"):
                trackings = trackings._filter_has_field_access(env)
            elif tracked:
                trackings = trackings.filtered(lambda t: t.field_id and not getattr(env[t.field_id.model]._fields.get(t.field_id.name), "groups", "x"))
            for tracking in trackings:
                field = tracking.field_id
                name = field.name if field else "field"
                if field and field.field_description:
                    labels[name] = field.field_description
                changed.append([name, _tracking_value(tracking, "old"), _tracking_value(tracking, "new")])
            if changed:
                versions.append({"creation": when, "owner": who, "data": json.dumps({"changed": changed})})
            if message.attachment_ids:
                attachment_logs.append({"creation": when, "owner": who, "comment_type": "Attachment", "content": ", ".join(message.attachment_ids.mapped("name"))})
            if not body.strip() or (changed and not message.body):
                continue
            internal = bool(message.subtype_id.internal) if message.subtype_id else False
            if message.message_type == "email" or (message.message_type == "comment" and not internal):
                # A message sent to the record's followers (Send message) or received by email.
                emails.append({"creation": when, "sender_full_name": who, "subject": message.subject or message.record_name or "", "content": body})
            elif message.message_type == "comment":
                # A Log note: what Odoo's chatter shows as an internal note.
                comments.append({"creation": when, "owner": who, "content": body})
            else:
                # Odoo's own notices on the record ("Quotation confirmed", "Stage changed").
                workflow.append({"creation": when, "owner": who, "content": body})
    attachments = []
    if "ir.attachment" in env:
        for attachment in env["ir.attachment"].search([("res_model", "=", record._name), ("res_id", "=", record.id)], order="create_date desc"):
            attachments.append({"name": str(attachment.id), "file_name": attachment.name, "file_url": f"/web/content/{attachment.id}", "is_private": 0 if attachment.public else 1})
    return {
        "docinfo": {
            "comments": comments,
            "workflow_logs": workflow,
            "versions": versions,
            "communications": emails,
            "attachment_logs": attachment_logs,
            "attachments": attachments,
        },
        "labels": labels,
    }


def get_attachment(env, spec):
    record = _record(env, spec, "get_attachment")
    wanted = str(spec.get("file") or "")
    if not wanted:
        raise CallSpecError('A "get_attachment" call needs "file".')
    Attachment = env["ir.attachment"]
    domain = [("res_model", "=", record._name), ("res_id", "=", record.id)]
    attachment = Attachment.search(domain + [("id", "=", int(wanted))], limit=1) if wanted.isdigit() else Attachment.browse()
    if not attachment:
        attachment = Attachment.search(domain + [("name", "=", wanted)], limit=1)
    if not attachment:
        raise CallSpecError(f'No file "{wanted}" is attached to {record._name} {record.display_name}.')
    if attachment.type == "url":
        return {"file": str(attachment.id), "file_name": attachment.name, "note": "This attachment is a link to another site, not a file kept in Odoo; it is not read here."}
    if (attachment.file_size or 0) > MAX_ATTACHMENT_BYTES:
        raise CallSpecError(f"This file is larger than {MAX_ATTACHMENT_BYTES / 1_000_000:.1f} MB, too large to read here; open it in Odoo.")
    # The file's bytes: "raw" (Odoo 20 has no "datas", and its raw is a value object); older Odoo keeps "datas" (base64).
    if "raw" in attachment._fields:
        content = attachment.raw or b""
        # Odoo 20 gives a binary value object (LocalBinaryFile); its bytes are .content.
        if hasattr(content, "content"):
            content = content.content or b""
    else:
        content = base64.b64decode(attachment.datas or b"")
    if isinstance(content, str):
        content = content.encode("utf-8")
    return {
        "file": str(attachment.id),
        "file_name": attachment.name,
        "content_type": attachment.mimetype or "application/octet-stream",
        "size": len(content),
        "content_base64": base64.b64encode(content).decode("ascii"),
    }


def add_comment(env, spec):
    record = _record(env, spec, "add_comment")
    text = str((spec.get("values") or {}).get("text") or "").strip()
    if not text:
        raise CallSpecError('An "add_comment" call needs the comment text.')
    if not hasattr(record, "message_post"):
        raise CallSpecError(f"{record._description or record._name} records have no chatter in Odoo, so a note cannot be added.")
    body = Markup("").join(Markup("<p>%s</p>") % line for line in text.split("\n"))
    message = record.message_post(body=body, message_type="comment", subtype_xmlid="mail.mt_note")
    return {"ok": True, "comment": message.id, "doctype": record._name, "name": record.display_name, "by": env.user.name, "text": text}


# How long a sent file is kept for attaching: until the user agrees, or this.
HELD_FILE_SECONDS = 15 * 60


def hold_file(env, content, file_name, mimetype):
    """Keeps a file the user sent in the chat, attached to nothing yet, for
    attaching to a record on their go-ahead; only its token and name go to
    the relay."""
    token = secrets.token_urlsafe(12)
    env["ir.attachment"].create({
        "name": file_name,
        "raw": content,
        "mimetype": mimetype or "application/octet-stream",
        "access_token": token,
        "public": False,
    })
    return token


def attach_file(env, spec):
    record = _record(env, spec, "attach_file")
    token = str(spec.get("file") or "")
    if not token:
        raise CallSpecError('An "attach_file" call needs "file".')
    oldest = fields.Datetime.subtract(fields.Datetime.now(), seconds=HELD_FILE_SECONDS)
    held = env["ir.attachment"].search([
        ("access_token", "=", token), ("create_uid", "=", env.uid), ("res_model", "=", False), ("create_date", ">=", oldest),
    ], limit=1)
    if not held:
        raise CallSpecError("That file is no longer kept (files are kept 15 minutes, for the user who sent them). Send it again with Attach a file.")
    # Odoo's own check, as for its paperclip: the user may write the record.
    record.check_access("write")
    held.write({"res_model": record._name, "res_id": record.id, "access_token": False})
    return {"ok": True, "file": str(held.id), "file_name": held.name, "private": True, "doctype": record._name, "name": record.display_name}
