# Forms (the relay's noviz-forms service): a create or update the AI prepares
# is shown to the user as a form built from Odoo's own form view of the model,
# with the values Odoo would show, and saved as the user. The same contract as
# the ERPNext app's forms (noviz-ai-plugin forms.py).
#
# form_definition: the form view's sections (its groups, then each notebook
# page) and fields in the view's order, with Odoo's own labels, types,
# selection choices, link targets, and whether each is shown, read-only and
# required: the view's conditions (invisible, readonly, required) evaluated on
# the record with Odoo's own evaluator, as the Odoo form does. A line table's
# columns are its embedded list's. The values: a record's own, or a new
# record's defaults with the values the AI prepared on top, and what Odoo
# computes from them (a new record in memory: totals, prices, terms). Nothing
# is saved here.
#
# save_form: saves the values the user saved, as the user, through the ORM:
# Odoo's access rights, record rules and validations apply. A new record is
# created; a record that exists gets its changed fields; a line with its id
# gets its changed columns, a line with no id is added.
from lxml import etree

from odoo import Command
from odoo.tools.safe_eval import safe_eval

from .dispatcher import CallSpecError, _related_id, plain_value, resolve_record

# Odoo field type -> the shared field type names the forms service lays out
# (ERPNext's names; every app sends these).
TYPES = {
    "char": "Data", "text": "Text", "integer": "Int", "float": "Float", "monetary": "Currency",
    "date": "Date", "datetime": "Datetime", "boolean": "Check", "selection": "Select",
    "many2one": "Link", "one2many": "Table",
}
# Widgets that show a figure or a control, not a value typed in a form.
SKIP_WIDGETS = {"statinfo", "statusbar", "x2many_buttons", "actionable_errors", "account-tax-totals-field", "sale-extra-totals", "percentpie", "stock_rescheduling_popover", "handle"}
# Never written from a form: the record's identity and state belong to Odoo
# (its state moves only through its own actions).
NEVER_WRITTEN = {"id", "display_name", "state", "create_uid", "create_date", "write_uid", "write_date"}
TRUE = ("1", "True", "true")


def _form_arch(model):
    view = model.get_views([(False, "form")])["views"]["form"]
    return etree.fromstring(view["arch"])


def _eval_context(record, parent=None):
    """The record's values as the view's conditions read them (a link as its id, lines as their ids)."""
    values = {}
    for name, field in record._fields.items():
        try:
            value = record[name]
        except Exception:  # noqa: BLE001 - a field this user cannot read: the condition sees it empty
            values[name] = False
            continue
        if field.type == "many2one":
            values[name] = value.id or False
        elif field.type in ("one2many", "many2many"):
            values[name] = value.ids
        else:
            values[name] = value
    env = record.env
    return {**values, "context": dict(env.context), "uid": env.uid, "current_company_id": env.company.id, "allowed_company_ids": env.companies.ids, "parent": parent or {}, "id": record.id if isinstance(record.id, int) else False}


def _holds(expression, context):
    """A view condition on the record: True, False, or an expression Odoo evaluates.
    One it cannot evaluate here (a client-only name) counts as not holding."""
    if expression is None:
        return False
    text = expression.strip()
    if text in TRUE:
        return True
    if text in ("0", "False", "false", ""):
        return False
    try:
        return bool(safe_eval(text, context))
    except Exception:  # noqa: BLE001
        return False


def _field_def(model, name, info, record, el, context, value, read_only=False):
    kind = TYPES.get(info["type"])
    field = {"fieldname": name, "label": el.get("string") or info.get("string") or name, "fieldtype": kind}
    if info["type"] == "selection":
        field["options"] = [key for key, _label in (info.get("selection") or [])]
    elif info["type"] == "many2one":
        field["options"] = model.env[info["relation"]]._description
    if info.get("required") or _holds(el.get("required"), context):
        field["reqd"] = True
    if read_only or info.get("readonly") or _holds(el.get("readonly"), context) or name in NEVER_WRITTEN:
        field["read_only"] = True
    field["value"] = value
    return field


def _table(model, name, info, record, el, context, read_only, given=()):
    comodel = model.env[info["relation"]]
    child_info = comodel.fields_get()
    lines = record[name]
    listing = next((c for c in el if c.tag in ("list", "tree")), None)
    if listing is None:
        listing = etree.fromstring(comodel.get_views([(False, "list")])["views"]["list"]["arch"])
    columns = []
    seen = set()
    parent = {k: v for k, v in context.items() if k != "parent"}
    for col in listing.iter("field"):
        cname = col.get("name")
        cinfo = child_info.get(cname)
        if not cinfo or cname in seen or TYPES.get(cinfo["type"]) in (None, "Table"):
            continue
        if col.get("widget") in SKIP_WIDGETS:
            continue
        # A column the list hides until the user picks it still shows when the
        # prepared lines give it a value, or Odoo requires it.
        if col.get("optional") == "hide" and cname not in given and not cinfo.get("required"):
            continue
        if _holds(col.get("column_invisible"), {"parent": parent, "context": context.get("context", {})}) or _holds(col.get("invisible"), {"parent": parent, "context": context.get("context", {})}):
            continue
        seen.add(cname)
        column = _field_def(comodel, cname, cinfo, lines[:0], col, {"parent": parent, "context": context.get("context", {})}, None, read_only=read_only)
        column.pop("value", None)
        columns.append(column)
    rows = []
    for line in lines:
        row = {c["fieldname"]: plain_value(line._fields[c["fieldname"]], line[c["fieldname"]]) for c in columns}
        if isinstance(line.id, int):
            row["name"] = str(line.id)
        rows.append(row)
    table = {"fieldname": name, "label": el.get("string") or info.get("string") or name, "fieldtype": "Table", "columns": columns, "rows": rows}
    if read_only:
        table["read_only"] = True
    return table


def _sections(model, record, values=None):
    """The form view's sections in its own order: the sheet's groups, then each notebook page."""
    info = model.fields_get()
    context = _eval_context(record)
    sections = []
    current = {"label": "", "columns": [[]]}
    seen = set()

    def field_of(el):
        name = el.get("name")
        fi = info.get(name)
        if not fi or name in seen or TYPES.get(fi["type"]) is None or el.get("widget") in SKIP_WIDGETS:
            return None
        if _holds(el.get("invisible"), context):
            return None
        seen.add(name)
        value = plain_value(record._fields[name], record[name])
        if fi["type"] == "one2many":
            rows = (values or {}).get(name)
            given = {k for row in rows if isinstance(row, dict) for k in row} if isinstance(rows, list) else set()
            return _table(model, name, fi, record, el, context, bool(fi.get("readonly") or _holds(el.get("readonly"), context)), given)
        return _field_def(model, name, fi, record, el, context, value)

    def walk(el, column_owner):
        nonlocal current
        if el.tag in ("header", "footer") or el.get("name") == "button_box":
            return
        if el.tag != "form" and _holds(el.get("invisible"), context):
            return
        if el.tag == "field":
            f = field_of(el)
            if f:
                current["columns"][-1].append(f)
            return
        if el.tag == "page":
            sections.append(current)
            current = {"label": el.get("string") or "", "columns": [[]]}
            for c in el:
                walk(c, True)
            return
        if el.tag == "group" and any(c.tag == "field" for c in el) and current["columns"][-1]:
            # A group of fields is a column of its section.
            current["columns"].append([])
        for c in el:
            walk(c, column_owner)

    walk(_form_arch(model), False)
    sections.append(current)
    sections = [{"label": s["label"], "columns": [c for c in s["columns"] if c]} for s in sections]
    return [s for s in sections if s["columns"]]


def _type_name(model, record):
    # The record's own type name when the model keeps one (account.move: Customer Invoice, Vendor Bill), else the model's.
    if "type_name" in record._fields and record.type_name:
        return record.type_name
    return model._description


def _write(model, values, record=None):
    """The form's values as Odoo writes them: a link by its name or id, an empty value as empty,
    lines by their id (changed columns) or as new lines."""
    out = {}
    for key, value in (values or {}).items():
        field = model._fields.get(key)
        if field is None or key in NEVER_WRITTEN:
            continue
        if field.type == "one2many":
            line_model = model.env[field.comodel_name]
            existing = set(record[key].ids) if record else set()
            commands = []
            for row in value if isinstance(value, list) else []:
                if not isinstance(row, dict):
                    continue
                vals = _write(line_model, {k: v for k, v in row.items() if k != "name"})
                row_id = str(row.get("name") or "")
                if row_id.isdigit() and int(row_id) in existing:
                    commands.append(Command.update(int(row_id), vals))
                elif not row_id:
                    commands.append(Command.create(vals))
            out[key] = commands
        elif field.type == "many2one":
            out[key] = _related_id(model.env[field.comodel_name], value) if value not in (None, "", False) else False
        elif field.type == "many2many":
            continue
        elif value in ("", None) and field.type != "char":
            out[key] = False
        elif field.type == "boolean":
            out[key] = value not in (0, "0", False, "false", "False")
        else:
            out[key] = value
    return out


def _company(model, spec, values):
    """The company selected in the chat is a new record's company, unless the values name one."""
    name = spec.get("company")
    if not name or "company_id" not in model._fields or "company_id" in values:
        return {}
    found = model.env["res.company"].search([("name", "=", name)], limit=1)
    return {"company_id": found.id} if found else {}


def form_definition(env, spec):
    if spec.get("from"):
        raise CallSpecError("This Odoo module does not make a record from an earlier document in a form yet.")
    model = _model(env, spec)
    values = spec.get("values") or {}
    if spec.get("name"):
        record = resolve_record(model, spec["name"])
        record.check_access("write")
        saved = {n: plain_value(f, record[n]) for n, f in record._fields.items() if f.type in TYPES and f.type != "one2many"}
        draft = record
        if values:
            # The prepared change shown on top of the record, in memory only.
            draft = model.new(_write(model, values, record), origin=record)
    else:
        model.check_access("create")
        saved = {}
        defaults = model.default_get(list(model._fields))
        draft = model.new({**defaults, **_company(model, spec, values), **_write(model, values)})
    definition = {"doctype": _type_name(model, draft), "sections": _sections(model, draft, values), "doc": _doc(draft)}
    if spec.get("name"):
        record = draft._origin or draft
        for section in definition["sections"]:
            for column in section["columns"]:
                for f in column:
                    if "columns" not in f and f["fieldname"] in saved and str(saved[f["fieldname"]] or "") != str(f.get("value") or ""):
                        f["saved"] = saved[f["fieldname"]]
        definition["name"] = str(record.id)
        definition["title"] = record.display_name
    return definition


def _doc(record):
    """The record's values the form's own conditions read (lines as their count)."""
    out = {}
    for name, field in record._fields.items():
        if name == "id":
            # A new record's id is Odoo's in-memory placeholder, not a value.
            continue
        if field.type in ("one2many", "many2many"):
            out[name] = [{}] * len(record[name])
        elif field.type in TYPES or field.type in ("char",):
            try:
                out[name] = plain_value(field, record[name])
            except Exception:  # noqa: BLE001
                out[name] = None
    return out


def _model(env, spec):
    name = spec.get("doctype")
    if not name or name not in env:
        raise CallSpecError(f'Odoo has no model "{name}" in this database (the app that provides it may not be installed).')
    return env[name]


def save_form(env, spec):
    if spec.get("from"):
        raise CallSpecError("This Odoo module does not make a record from an earlier document in a form yet.")
    model = _model(env, spec)
    values = {k: v for k, v in (spec.get("values") or {}).items() if k not in NEVER_WRITTEN}
    if spec.get("name"):
        record = resolve_record(model, spec["name"])
        record.check_access("write")
        record.write(_write(model, values, record))
    else:
        record = model.create({**_company(model, spec, values), **_write(model, values)})
    # What Odoo saved for each value given (the relay names what Odoo kept differently), and the record's reference.
    shown = {k: plain_value(record._fields[k], record[k]) for k in values if k in record._fields and k != "name" and record._fields[k].type not in ("one2many", "many2many")}
    reference = record.name if "name" in record._fields and isinstance(record.name, str) and record.name not in ("", "/") else str(record.id)
    return {**shown, "name": reference, "id": record.id}
