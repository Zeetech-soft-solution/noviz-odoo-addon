# Grouped figures computed by Odoo itself (read_group), for the relay's
# grouped answers: the same contract as the ERPNext app's aggregate call
# (noviz-ai-plugin aggregate.py), so the relay asks every app the same way.
# Odoo groups and sums in the database under the signed-in user's access
# rights and record rules; only the requested page of groups goes back.
#
# spec:
#   doctype      Odoo model
#   filters      filters for every metric ([field, op, value]; a linked
#                record's field as "partner_id.country_id")
#   group_by     a field, or a linked record's field ("partner_id.country_id");
#                empty for the overall figures only
#                "partner_id.id" groups by the linked record itself: the key is its id
#   metrics      [{"name", "op": sum|avg|count|min|max, "field" (not for count),
#                "filters" (optional, win over the shared filters on the same field)}]
#   carry_fields fields shown next to each group, tied to it ("partner_id.email")
#   sort         "metric" (first metric, highest first; default) or "key"
#   page_index (1-based), page_count (at most MAX_PAGE)
#   all_groups   every group in one answer (at most MAX_ALL_GROUPS), not one page
#
# Returns {"groups": [{"key", <metric names>, <carried fields>}], "totalGroups",
# "pageIndex", "pageCount", "hasMore", "overall": {<metric name>: value}}.
# A group's key is what a list shows for that value (a linked record's
# display name), so grouped figures and listed rows name groups alike.
from .dispatcher import CallSpecError, domain_for, linked_id, plain_value

MAX_METRICS = 24
MAX_PAGE = 20
MAX_ALL_GROUPS = 25000
OPS = {"sum": "sum", "avg": "avg", "min": "min", "max": "max"}
DATE_TYPES = ("date", "datetime")


def _filters(items):
    out = []
    for item in items or []:
        if isinstance(item, dict):
            item = [item.get("field") or item.get("fieldname"), item.get("operator") or item.get("op"), item.get("value")]
        out.append(list(item[1:] if len(item) == 4 else item))
    return out


def _merge(base, own):
    """A metric's own filters win over the shared filters on the same field."""
    own = _filters(own)
    fields = {f[0] for f in own}
    return [f for f in _filters(base) if f[0] not in fields] + own


def _field_at(model, path):
    """The field a path names ("partner_id.country_id"), through many2one links."""
    names = path.split(".")
    for i, name in enumerate(names):
        field = model._fields.get(name)
        if field is None:
            raise CallSpecError(f'Odoo model {model._name} has no field "{name}".')
        if i < len(names) - 1:
            if field.type != "many2one":
                raise CallSpecError(f'"{path}": only a link to one record can be followed in Odoo.')
            model = model.env[field.comodel_name]
    return field


def _groupby_spec(model, path):
    # A date groups by its day, as the record shows it.
    return f"{path}:day" if _field_at(model, path).type in DATE_TYPES else path


def _key(field, value, by_id=False):
    if by_id:
        return value.id if value else "(none)"
    if value is None or value is False or value == "":
        return "(none)"
    if field.type == "datetime" and hasattr(value, "date"):
        # Grouped by its day (_groupby_spec): the day names the group.
        return value.date().isoformat()
    shown = plain_value(field, value)
    return "(none)" if shown in (None, "") else shown


def _combine(op, a, b, count_a, count_b):
    if a is None:
        return b
    if b is None:
        return a
    if op in ("sum", "count"):
        return a + b
    if op == "min":
        return min(a, b)
    if op == "max":
        return max(a, b)
    total = (count_a or 0) + (count_b or 0)
    return (a * (count_a or 0) + b * (count_b or 0)) / total if total else None


def _sort_value(value):
    # Empty values last; numbers with numbers, dates (text) with text.
    return (value is not None, value if value is not None else 0)


def run_aggregate(env, spec):
    model_name = spec.get("doctype")
    metrics = spec.get("metrics") or []
    if not model_name or model_name not in env:
        raise CallSpecError(f'Odoo has no model "{model_name}" in this database (the app that provides it may not be installed).')
    if not metrics:
        raise CallSpecError("An aggregate call needs at least one metric.")
    if len(metrics) > MAX_METRICS:
        raise CallSpecError(f"At most {MAX_METRICS} metrics in one aggregate call.")
    model = env[model_name]
    model.check_access("read")

    group_by = spec.get("group_by") or None
    carry = [c for c in (spec.get("carry_fields") or []) if isinstance(c, str) and c and c != group_by]
    # Grouped by the record a link points at: Odoo groups by the link, the key is the record's id.
    link = linked_id(model, group_by) if group_by else None
    group_by = link or group_by
    by_id = bool(link)
    group_field = _field_at(model, group_by) if group_by else None
    carry_fields = {c: _field_at(model, c) for c in carry}
    groupby = [_groupby_spec(model, group_by)] if group_by else []

    names = []
    groups = {}
    overall = {}
    keys_seen = []
    for m in metrics:
        op = m.get("op")
        if op != "count" and op not in OPS:
            raise CallSpecError(f'Unsupported aggregate op "{op}".')
        field = m.get("field")
        if op != "count":
            if not field:
                raise CallSpecError(f'A "{op}" metric needs a field.')
            _field_at(model, field)
            if "." in field:
                raise CallSpecError(f'"{field}": a figure is computed on the model\'s own field.')
        name = m.get("name") or f"{op}_{field or 'id'}"
        names.append(name)
        aggregate = "__count" if op == "count" else f"{field}:{OPS[op]}"
        domain = domain_for(model, _merge(spec.get("filters"), m.get("filters")))

        # The figure over everything (correct for avg, min and max too).
        total = model.read_group(domain, [], [aggregate])
        overall[name] = total[0][0] if total else None
        if not group_by:
            continue
        keys_seen.append(domain)
        weights = {}
        for row in model._read_group(domain, groupby, [aggregate, "__count"]):
            key = _key(group_field, row[0], by_id)
            entry = groups.setdefault(key, {"key": key})
            if by_id and link in carry:
                entry[link.replace(".", "_")] = plain_value(group_field, row[0])
            # Two values shown alike (two records with one display name) are one
            # group, as a list shows them: their figures combine.
            entry[name] = _combine(op, entry.get(name), row[1], weights.get(key, 0), row[2]) if name in entry else row[1]
            weights[key] = weights.get(key, 0) + (row[2] or 0)

    carry = [c for c in carry if not (by_id and c == link)]
    if carry and groups:
        # Carried fields, read with their group (they belong to it), over every
        # metric's records: a group missing from one metric still gets them.
        # A field not tied to its group keeps the first value read.
        spec_carry = [_groupby_spec(model, c) for c in carry]
        for domain in keys_seen:
            if all(entry.get(c.replace(".", "_")) is not None for entry in groups.values() for c in carry):
                break
            for row in model._read_group(domain, [*groupby, *spec_carry], ["__count"]):
                entry = groups.get(_key(group_field, row[0], by_id))
                if entry is None:
                    continue
                for i, c in enumerate(carry, start=1):
                    alias = c.replace(".", "_")
                    if entry.get(alias) is None:
                        entry[alias] = plain_value(carry_fields[c], row[i])

    zero_when_missing = {n for n, m in zip(names, metrics) if m.get("op") in ("sum", "count")}
    for entry in groups.values():
        for n in names:
            if n not in entry:
                entry[n] = 0 if n in zero_when_missing else None
    ordered = sorted(groups.values(), key=lambda g: str(g["key"]))
    if spec.get("sort") != "key":
        ordered.sort(key=lambda g: _sort_value(g.get(names[0])), reverse=True)

    if spec.get("all_groups"):
        if len(ordered) > MAX_ALL_GROUPS:
            raise CallSpecError(f"More than {MAX_ALL_GROUPS} groups; narrow the question.")
        page_count = max(1, len(ordered))
        page_index = 1
    else:
        page_count = max(1, min(int(spec.get("page_count") or MAX_PAGE), MAX_PAGE))
        page_index = max(1, int(spec.get("page_index") or 1))
    start = (page_index - 1) * page_count
    return {
        "groups": ordered[start : start + page_count],
        "totalGroups": len(ordered),
        "pageIndex": page_index,
        "pageCount": page_count,
        "hasMore": start + page_count < len(ordered),
        "overall": overall,
    }
