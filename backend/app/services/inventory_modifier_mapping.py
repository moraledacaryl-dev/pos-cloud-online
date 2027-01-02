"""Explicit owner-reviewed POS-to-Inventory combination mappings.

The configuration is private, optional and defaults off. Match typed IDs,
never labels, prices or catalog guesses. Only the original outbox stores the
approved mapping snapshot; retries and reversals never consult current config.
"""
import json
from hashlib import sha256


def require(ok):
    if not ok:
        raise ValueError('Reviewed Inventory modifier mapping is missing or invalid.')


def _pairs(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def _text(value, limit=150):
    require(isinstance(value, str) and value == value.strip() and 0 < len(value) <= limit)
    return value


def _id(value):
    require(type(value) in (int, str))
    return ('int', value) if type(value) is int else ('str', _text(value))


def _positive_id(value):
    require(type(value) is int and value > 0)
    return value


def _choice(group_id, option_id):
    return (_id(group_id), _id(option_id))


def _choices(values):
    require(isinstance(values, list) and 0 < len(values) <= 30)
    keys = []
    for row in values:
        require(isinstance(row, dict) and set(row) == {'group_id', 'option_id'})
        keys.append(_choice(row['group_id'], row['option_id']))
    require(len(keys) == len(set(keys)))
    return tuple(sorted(keys))


def _selection(line):
    evidence = line.get('modifier_evidence')
    require(isinstance(evidence, list) and evidence)
    choices = []
    group_ids = set()
    for group in evidence:
        require(isinstance(group, dict) and set(group) == {'group_id', 'options'})
        identity = _id(group['group_id'])
        require(identity not in group_ids and isinstance(group['options'], list) and group['options'])
        group_ids.add(identity)
        for option in group['options']:
            require(isinstance(option, dict) and set(option) == {'option_id', 'label', 'price_delta'})
            choices.append({'group_id': group['group_id'], 'option_id': option['option_id']})
    return _choices(choices)


def inventory_keys(raw):
    require(isinstance(raw, list) and len(raw) <= 30)
    keys = [_text(key) for key in raw]
    require(all('|' not in key for key in keys) and len(keys) == len(set(keys)))
    require(keys == sorted(keys))
    return keys


def _mapping_identity(row):
    return (_positive_id(row['catalog_item_id']), _text(row['external_product_id']),
            _choices(row['pos_choices']))


def resolve(line, product_id, raw, pin):
    """Return canonical keys and the complete private reviewed mapping proof."""
    require(isinstance(raw, str) and len(raw) <= 2000000
            and isinstance(pin, str) and sha256(raw.encode()).hexdigest() == pin)
    config = json.loads(raw, object_pairs_hook=_pairs)
    require(isinstance(config, dict) and set(config) == {'revision', 'rows'})
    revision = _text(config['revision'])
    require(isinstance(config['rows'], list) and 0 < len(config['rows']) <= 1000)
    index = {}
    for row in config['rows']:
        require(isinstance(row, dict) and set(row) == {
            'catalog_item_id', 'external_product_id', 'pos_choices',
            'inventory_modifier_keys', 'state', 'review_reference'})
        identity = _mapping_identity(row)
        require(identity not in index and row['state'] in ('approved', 'pending', 'revoked'))
        _text(row['review_reference'])
        require(inventory_keys(row['inventory_modifier_keys']))
        index[identity] = row
    identity = (_positive_id(line.get('catalog_item_id')), _text(product_id), _selection(line))
    chosen = index.get(identity)
    require(chosen and chosen['state'] == 'approved')
    # The snapshot records the exact reviewed row, not any mutable live config.
    return {
        'revision': revision, 'configuration_sha256': pin, 'line_id': _positive_id(line.get('id')),
        **chosen,
    }


def verify_snapshot(line, product_id, keys, proof):
    require(isinstance(proof, dict) and set(proof) == {
        'revision', 'configuration_sha256', 'line_id', 'catalog_item_id', 'external_product_id',
        'pos_choices', 'inventory_modifier_keys', 'state', 'review_reference'})
    require(proof['line_id'] == _positive_id(line.get('id')) and proof['state'] == 'approved')
    _text(proof['revision'])
    digest = proof['configuration_sha256']
    require(isinstance(digest, str) and len(digest) == 64 and all(c in '0123456789abcdef' for c in digest))
    _text(proof['review_reference'])
    require(_mapping_identity(proof) == (
        _positive_id(line.get('catalog_item_id')), _text(product_id), _selection(line)))
    require(inventory_keys(proof['inventory_modifier_keys']) == inventory_keys(keys) and bool(keys))
