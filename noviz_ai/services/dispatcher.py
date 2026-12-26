# The generic call executor. The relay sends a literal instruction
# ({kind, doctype, filters, fields, values}) with Odoo model and field
# names; this runs it through the ORM as the signed-in user, so Odoo's own
# access rights, record rules and validations apply exactly as they do in
# the Odoo interface. Nothing here knows what a quotation or a customer is.
import datetime

from odoo import Command
from odoo.exceptions import AccessError, MissingError, UserError, ValidationError

# get_activity, get_attachment, add_comment: a record's chatter and attachments (activity.py).
ACTIVITY_KINDS = {"get_activity", "get_attachment", "add_comment", "attach_file"}
SUPPORTED_KINDS = {"get_list", "get_doc", "create_doc", "update_doc", "aggregate", "batch", "form_definition", "save_form"} | ACTIVITY_KINDS
# batch: several reads in one round trip, each run as the same user; every read
# gets its own result or its own error, in order (as the ERPNext app's batch).
BATCHABLE_KINDS = {"get_list", "get_doc", "aggregate", "get_activity", "get_attachment", "form_definition"}
MAX_BATCH = 10

# The relay's filter operators (shared with the ERPNext plugin) -> Odoo domain operators.
OPERATORS = {
    "=": "=", "!=": "!=", ">": ">", "<": "<", ">=": ">=", "<=": "<=",
    "like": "ilike", "not like": "not ilike", "in": "in", "not in": "not in",
}

# Fields tried, in order, when a record is referenced by text instead of its id.
REFERENCE_FIELDS = ("name", "code", "default_code")

DEFAULT_PAGE_SIZE = 20


class CallSpecError(Exception):
    """A call the relay asked for that cannot be run as given."""


def _batch_item(env, item):
    """One read of a batch: its result, or its own error (one failed read never
    fails the others). Never a write. Each read in its own savepoint."""
    if not isinstance(item, dict) or item.get("kind") not in BATCHABLE_KINDS:
        return {"error": "Only reads can run in a batch."}
    return safe_execute(env, item)


def execute_call_spec(env, spec):
    kind = spec.get("kind")
    if kind not in SUPPORTED_KINDS:
        raise CallSpecError(f'This Odoo module cannot run call kind "{kind}" (supported: {sorted(SUPPORTED_KINDS)}).')
    if kind == "batch":
        return {"results": [_batch_item(env, item) for item in (spec.get("requests") or [])[:MAX_BATCH]]}
    if kind == "aggregate":
        from .aggregate import run_aggregate

        return run_aggregate(env, spec)
    if kind in ("form_definition", "save_form"):
        from . import forms

        # Odoo's own refusals pass on as they are; anything else is answered as
        # an error the form shows, never a failed chat.
        try:
            return getattr(forms, kind)(env, spec)
        except (AccessError, MissingError, UserError, ValidationError, CallSpecError):
            raise
        except Exception as e:  # noqa: BLE001
            raise CallSpecError(f"Odoo could not {'read' if kind == 'form_definition' else 'save'} this form ({type(e).__name__}: {e}).") from e
    if kind in ACTIVITY_KINDS:
        from . import activity

        # Read after an answer as well as when asked: Odoo's own refusals pass on
        # as they are; anything else is answered as an error, never a failed chat.
        try:
            return getattr(activity, kind)(env, spec)
        except (AccessError, MissingError, UserError, ValidationError, CallSpecError):
            raise
        except Exception as e:  # noqa: BLE001
            raise CallSpecError(f"Odoo could not read this record's chatter ({type(e).__name__}: {e}).") from e
    model_name = spec.get("doctype")
    if not model_name or model_name not in env:
        raise CallSpecError(f'Odoo has no model "{model_name}" in this database (the app that provides it may not be installed).')
    model = env[model_name]

    if kind == "get_list":
        model.check_access("read")
        fields, line_fields = _split_fields(model, spec.get("fields") or ["display_name"])
        records = model.search(
            _domain(model, spec.get("filters")),
            order=_order(model, spec.get("order_by")),
            limit=spec.get("limit") or DEFAULT_PAGE_SIZE,
            offset=spec.get("start") or 0,
        )
        return [_read_record(record, fields, line_fields) for record in records]

    if kind == "get_doc":
        record = resolve_record(model, spec.get("name"))
        record.check_access("read")
        fields, line_fields = _split_fields(model, spec.get("fields") or [])
        if not fields and not line_fields:
            fields = [name for name, field in model._fields.items() if _plain_field(field)]
        return _read_record(record, fields, line_fields)

    values = spec.get("values")
    if not isinstance(values, dict):
        raise CallSpecError(f'A "{kind}" call needs "values".')

    if kind == "create_doc":
        record = model.create(_write_values(model, values, allow_lines=True))
    else:
        record = resolve_record(model, spec.get("name"))
        record.check_access("write")
        record.write(_write_values(model, values, allow_lines=False))
    fields = [name for name in values if name in model._fields and _plain_field(model._fields[name])]
    return _read_record(record, ["display_name", *fields], {})


def safe_execute(env, spec):
    """Runs one call in its own savepoint, so a refused write is rolled back
    on its own and the conversation can continue. Odoo's refusal is returned
    as {"error": ...} for the AI to read and explain."""
    try:
        with env.cr.savepoint():
            return execute_call_spec(env, spec)
    except AccessError as e:
        return {"error": f"You do not have permission to do that in Odoo: {e}"}
    except MissingError as e:
        return {"error": f"That record does not exist in Odoo (it may have been deleted): {e}"}
    except (UserError, ValidationError) as e:
        return {"error": f"Odoo rejected that: {e}"}
    except CallSpecError as e:
        return {"error": str(e)}


# ---------- reading ----------

def _plain_field(field):
    return field.store and field.type not in ("binary", "one2many", "many2many", "html", "properties", "json")


def _split_fields(model, requested):
    """Splits requested fields into the record's own fields and
    "<one2many>.<field>" line fields grouped by their one2many."""
    fields, line_fields = [], {}
    for name in requested:
        if "." in name:
            parent, child = name.split(".", 1)
            if model._fields.get(parent) is not None and model._fields[parent].type == "one2many":
                line_fields.setdefault(parent, []).append(child)
                continue
            if linked_id(model, name):
                # The id of the record a link points at, beside its display name.
                fields.append(name)
                continue
            raise CallSpecError(f'"{name}" is not a line field of {model._name}.')
        if name not in model._fields:
            raise CallSpecError(f'Odoo model {model._name} has no field "{name}".')
        if name not in fields:
            fields.append(name)
    return fields, line_fields


def linked_id(model, path):
    """The link whose record's id a path names ("partner_id.id" -> "partner_id"), or None."""
    parent, _, child = path.rpartition(".")
    field = model._fields.get(parent) if child == "id" else None
    return parent if field is not None and field.type == "many2one" else None


def _read_record(record, fields, line_fields):
    row = {"id": record.id}
    for name in fields:
        link = linked_id(record, name)
        if link:
            row[name] = record[link].id or None
            continue
        row[name] = _plain_value(record._fields[name], record[name])
    for parent, children in line_fields.items():
        lines = record[parent]
        child_model = lines.browse()
        valid = [c for c in children if c in child_model._fields]
        row[parent] = [{c: _plain_value(line._fields[c], line[c]) for c in valid} for line in lines]
    return row


def _plain_value(field, value):
    """Odoo values as plain JSON: related records become their display
    names, empty values None, dates ISO strings."""
    if field.type == "many2one":
        return value.display_name if value else None
    if field.type in ("one2many", "many2many"):
        return ", ".join(value.mapped("display_name"))
    if field.type == "boolean":
        return bool(value)
    if value is False or value is None:
        return None
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return value


def _order(model, order_by):
    """Keeps only the ordering terms on stored fields of this model."""
    if not order_by:
        return None
    terms = []
    for part in order_by.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        field = model._fields.get(bits[0])
        if field is None or not field.store:
            continue
        direction = bits[1].lower() if len(bits) > 1 and bits[1].lower() in ("asc", "desc") else "asc"
        terms.append(f"{bits[0]} {direction}")
    return ", ".join(terms) or None


# ---------- filters ----------

def _check_path(model, path):
    """A field, or a linked record's field ("partner_id.country_id"): Odoo
    domains follow relations themselves, under the same access rules."""
    names = str(path or "").split(".")
    for i, name in enumerate(names):
        field = model._fields.get(name)
        if field is None:
            raise CallSpecError(f'Odoo model {model._name} has no field "{name}" to filter on.')
        if i < len(names) - 1:
            if not field.relational:
                raise CallSpecError(f'"{path}": "{name}" is not a link to other records.')
            model = model.env[field.comodel_name]


def domain_for(model, filters):
    """The relay's filters as an Odoo domain (aggregate.py reads with it)."""
    return _domain(model, filters)


def plain_value(field, value):
    """A value as lists return it (aggregate.py names groups with it)."""
    return _plain_value(field, value)


def _domain(model, filters):
    domain = []
    for item in filters or []:
        if isinstance(item, dict):
            item = [item.get("field") or item.get("fieldname"), item.get("operator") or item.get("op"), item.get("value")]
        if len(item) == 4:  # [doctype, field, op, value] form
            item = item[1:]
        field_name, op, value = item
        _check_path(model, field_name)
        op = (op or "=").lower()
        if op == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
            domain += [(field_name, ">=", value[0]), (field_name, "<=", value[1])]
            continue
        if op == "is":
            domain.append((field_name, "!=" if str(value).lower() == "set" else "=", False))
            continue
        if op not in OPERATORS:
            raise CallSpecError(f'Filter operator "{op}" is not supported.')
        if op in ("like", "not like") and isinstance(value, str):
            value = value.strip("%")
        if op in ("in", "not in") and field_name.rpartition(".")[2] == "id" and isinstance(value, (list, tuple)):
            # Record ids come back as text; Odoo compares them as numbers.
            value = [int(v) if isinstance(v, str) and v.strip().isdigit() else v for v in value]
        domain.append((field_name, OPERATORS[op], value))
    return domain


# ---------- writing ----------

def resolve_record(model, reference):
    """A record by its database id or by its reference text (a document
    number such as S00012, an account code, a product code)."""
    if reference in (None, ""):
        raise CallSpecError("The call needs the record's id or reference.")
    if isinstance(reference, int) or (isinstance(reference, str) and reference.strip().isdigit()):
        record = model.browse(int(reference)).exists()
        if record:
            return record
    text = str(reference).strip()
    for field_name in REFERENCE_FIELDS:
        if field_name in model._fields and model._fields[field_name].store:
            found = _in_current_company(model.search([(field_name, "=", text)], limit=10))
            if len(found) == 1:
                return found
    found = model.search([("display_name", "=ilike", text)], limit=2)
    if len(found) == 1:
        return found
    raise MissingError(f"No single {model._description} found for '{text}'.")


def _in_current_company(found):
    """One reference or name in several companies (each numbers and names its
    own records): the record of the user's current company, as Odoo's own
    defaults pick it."""
    if len(found) > 1 and "company_id" in found._fields:
        own = found.filtered(lambda r: r.company_id == found.env.company)
        if len(own) == 1:
            return own
        # Or the one record every company shares.
        shared = found.filtered(lambda r: not r.company_id)
        if not own and len(shared) == 1:
            return shared
    return found


def _related_id(comodel, value):
    """A related record from an id or a name, matched exactly first and then
    partially; several partial matches are returned to the AI to choose."""
    if isinstance(value, int):
        return value
    if isinstance(value, dict) and value.get("id"):
        return int(value["id"])
    text = str(value).strip()
    if text.isdigit() and comodel.browse(int(text)).exists():
        return int(text)
    exact = _in_current_company(comodel.search([("display_name", "=ilike", text)], limit=10))
    if len(exact) == 1:
        return exact.id
    partial = _in_current_company(comodel.search([("display_name", "ilike", text)], limit=6))
    if len(partial) == 1:
        return partial.id
    if not partial:
        raise CallSpecError(f"No {comodel._description} named '{text}' was found in Odoo.")
    names = ", ".join(partial[:5].mapped("display_name"))
    raise CallSpecError(f"Several {comodel._description} records match '{text}': {names}. Which one is meant?")


def _write_values(model, values, allow_lines):
    out = {}
    for name, value in values.items():
        field = model._fields.get(name)
        if field is None:
            raise CallSpecError(f'Odoo model {model._name} has no field "{name}".')
        if field.type == "many2one":
            out[name] = _related_id(model.env[field.comodel_name], value) if value not in (None, "", False) else False
        elif field.type == "many2many":
            items = value if isinstance(value, list) else [value]
            out[name] = [Command.set([_related_id(model.env[field.comodel_name], v) for v in items if v not in (None, "")])]
        elif field.type == "one2many":
            if not allow_lines:
                raise CallSpecError("Lines cannot be changed through an update here; open the document in Odoo to edit its lines.")
            line_model = model.env[field.comodel_name]
            out[name] = [Command.create(_write_values(line_model, line, allow_lines=False)) for line in value or []]
        else:
            out[name] = value
    return out
