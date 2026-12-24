"""Explicit plugin tool registration; never exposes arbitrary module attributes."""
import copy
import inspect
import json
import re
import threading

from jsonschema import Draft202012Validator, validators
from referencing import Registry

StrictValidator = validators.extend(Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine('integer',
        lambda checker, value: isinstance(value, int) and not isinstance(value, bool)))


class ToolError(ValueError):
    pass


def _no_remote_references(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ('$ref', '$dynamicRef') and (not isinstance(child, str) or not child.startswith('#')):
                raise ValueError('external_schema_reference')
            _no_remote_references(child)
    elif isinstance(value, list):
        for child in value:
            _no_remote_references(child)


class Tools:
    def __init__(self, active=lambda owner: True):
        self.active = active
        self.lock = threading.RLock()
        self.entries = {}

    def register(self, owner, name, description, handler, schema, permission='read'):
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,47}', owner):
            raise ValueError('invalid_owner')
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,47}', name):
            raise ValueError('invalid_tool_name')
        if permission not in ('read', 'control', 'configure') or not callable(handler):
            raise ValueError('invalid_tool')
        if inspect.iscoroutinefunction(handler):
            raise ValueError('handlers_must_be_synchronous')
        if not isinstance(description, str) or not 1 <= len(description) <= 2000:
            raise ValueError('invalid_description')
        schema = copy.deepcopy(schema)
        if len(json.dumps(schema)) > 32768 or schema.get('type') != 'object':
            raise ValueError('invalid_schema')
        _no_remote_references(schema)
        schema['additionalProperties'] = False
        Draft202012Validator.check_schema(schema)
        full_name = owner + '__' + name
        with self.lock:
            if full_name in self.entries:
                raise ValueError('duplicate_tool')
            self.entries[full_name] = dict(name=full_name, owner=owner, description=description,
                handler=handler, schema=schema, permission=permission,
                validator=StrictValidator(schema, registry=Registry()))
        return full_name

    def unregister(self, owner):
        with self.lock:
            self.entries = {k: v for k, v in self.entries.items() if v['owner'] != owner}

    def visible(self, permissions):
        with self.lock:
            return [dict(v) for v in self.entries.values()
                    if v['permission'] in permissions and self.active(v['owner'])]

    def execute(self, name, arguments, authorize):
        with self.lock:
            entry = self.entries.get(name)
            if entry is None or not self.active(entry['owner']):
                raise ToolError('unknown_tool')
            if not authorize(entry['permission']):
                raise ToolError('permission_denied')
            try:
                # bool is not an integer for MCP even though Python subclasses int.
                json.dumps(arguments, allow_nan=False)
                entry['validator'].validate(arguments)
            except Exception:
                raise ToolError('invalid_parameters') from None
            handler = entry['handler']
        # Do not keep registration locked while trusted plugin code executes.
        # Discovery/unregistration must not wait behind a handler's own locks.
        return handler(**arguments)


def object_schema(properties=None, required=()):
    return {'type': 'object', 'properties': properties or {}, 'required': list(required),
            'additionalProperties': False}
