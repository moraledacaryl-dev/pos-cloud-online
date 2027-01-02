"""Capture validated POS choices. These identifiers are never Inventory keys."""
import json

from app.services.financial_precision import _validated_money


def _identifier(value):
    return ((isinstance(value, str) and bool(value.strip()))
            or (type(value) is int))


def supplied(line):
    fields = line if isinstance(line, dict) else getattr(line, 'model_fields_set', ())
    return 'modifiers' in fields


def creation_presence(lines):
    # The legacy request digest serializes a missing list as []. Keep its
    # existing bytes and bind presence separately for newly accepted orders.
    return ''.join('1' if supplied(line) else '0' for line in lines)


def capture(line, raw_groups, selections):
    """Called after price validation against the same locked catalog row."""
    if not supplied(line):
        return None
    if not isinstance(selections, list):
        raise ValueError('Expected a list of modifier selections.')
    groups = json.loads(raw_groups or '[]')
    result = []
    for selection in selections:
        requested_id = selection['id']
        matches = [g for g in groups if isinstance(g, dict)
                   and str(g.get('id') or '') == str(requested_id or '')]
        if len(matches) != 1 or not _identifier(matches[0].get('id')):
            raise ValueError('Modifier group identity is ambiguous.')
        group_id = matches[0]['id']
        options = matches[0]['options']
        chosen = []
        for label in selection.get('labels') or []:
            matches_by_label = [o for o in options if isinstance(o, dict) and o.get('label') == label]
            if len(matches_by_label) != 1 or not label.strip():
                raise ValueError('Modifier option identity is ambiguous.')
            # Older catalog options have labels only. Retain the exact label
            # with a null ID and never infer an identifier from a price or label.
            option_id = matches_by_label[0].get('id')
            if option_id is not None and (
                not _identifier(option_id)
                or sum(isinstance(o, dict) and type(o.get('id')) is type(option_id)
                       and o.get('id') == option_id for o in options) != 1
            ):
                raise ValueError('Modifier option identity is ambiguous.')
            delta = _validated_money(matches_by_label[0].get('price_delta') or 0,
                                     'Accepted modifier adjustment', allow_negative=True)
            chosen.append({'option_id': option_id, 'label': label,
                           'price_delta': format(delta, 'f')})
        result.append({'group_id': group_id, 'options': chosen})
    return json.dumps(result, separators=(',', ':'), allow_nan=False)
