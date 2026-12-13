"""Validate explicitly submitted structured results without repairing their contents."""
import json
from jsonschema import Draft202012Validator


def validate_result(value, schema):
    if schema is None or not isinstance(value, dict):
        raise ValueError('structured completion requires an object and an output schema')
    json.dumps(value, ensure_ascii=False, allow_nan=False)
    error = next(Draft202012Validator(schema).iter_errors(value), None)
    if error is not None:
        path = '.'.join(map(str, error.absolute_path))[:128] or '$'
        # Do not expose the full jsonschema exception, which includes input values.
        raise ValueError(f'output schema violation at {path}: {error.validator}')
    return value


def decode_result(content):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON field')
            result[key] = value
        return result
    try:
        value = json.loads(content, object_pairs_hook=unique)
    except (TypeError, json.JSONDecodeError):
        raise ValueError('summary must contain a complete JSON object') from None
    json.dumps(value, allow_nan=False)
    return value


def parse_result(content, schema):
    return validate_result(decode_result(content), schema)
