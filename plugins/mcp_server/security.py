"""Local client credentials and bounded, parameter-free audit history."""
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager

PERMISSIONS = frozenset(('read', 'control', 'configure'))


class Store:
    def __init__(self, path):
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        self.path = str(path)
        if os.path.islink(self.path):
            raise ValueError('credential_store_symlink')
        self.lock = threading.RLock()
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS clients (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, token TEXT NOT NULL,
                    permissions TEXT NOT NULL, enabled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY, time REAL NOT NULL, client TEXT NOT NULL,
                    tool TEXT NOT NULL, outcome TEXT NOT NULL);
            ''')
        os.chmod(self.path, 0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def clients(self, reveal=False):
        with self.lock, self.connect() as db:
            result = [dict(row) for row in db.execute('SELECT * FROM clients ORDER BY name')]
        for item in result:
            item['permissions'] = json.loads(item['permissions'])
            if not reveal:
                item.pop('token')
        return result

    def create(self, name, permissions=('read',)):
        name = str(name).strip()
        if not name or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError('invalid_client_name')
        permissions = sorted(set(permissions))
        if not permissions or not set(permissions) <= PERMISSIONS:
            raise ValueError('invalid_permissions')
        with self.lock, self.connect() as db:
            if db.execute('SELECT count(*) FROM clients').fetchone()[0] >= 100:
                raise ValueError('client_limit')
            identifier = secrets.token_hex(12)
            db.execute('INSERT INTO clients VALUES (?, ?, ?, ?, 1)',
                       (identifier, name, secrets.token_urlsafe(32), json.dumps(permissions)))
        return identifier

    def update(self, identifier, action, permissions=None):
        if action not in ('revoke', 'rotate', 'permissions', 'delete'):
            raise ValueError('invalid_client_action')
        with self.lock, self.connect() as db:
            if not db.execute('SELECT 1 FROM clients WHERE id=?', (identifier,)).fetchone():
                raise ValueError('unknown_client')
            if action == 'revoke':
                db.execute('UPDATE clients SET enabled=0 WHERE id=?', (identifier,))
            elif action == 'rotate':
                db.execute('UPDATE clients SET token=?, enabled=1 WHERE id=?',
                           (secrets.token_urlsafe(32), identifier))
            elif action == 'delete':
                db.execute('DELETE FROM clients WHERE id=?', (identifier,))
            else:
                permissions = sorted(set(permissions or ()))
                if not permissions or not set(permissions) <= PERMISSIONS:
                    raise ValueError('invalid_permissions')
                db.execute('UPDATE clients SET permissions=? WHERE id=?',
                           (json.dumps(permissions), identifier))

    def authenticate(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return None
        for client in self.clients(reveal=True):
            if client['enabled'] and hmac.compare_digest(client['token'], token):
                client.pop('token')
                return client
        return None

    def authorize(self, identifier, permission):
        return any(c['id'] == identifier and c['enabled'] and
                   permission in c['permissions'] for c in self.clients())

    def audit(self, client, tool, outcome):
        # Caller supplies only registered tool IDs and fixed outcome codes.
        with self.lock, self.connect() as db:
            db.execute('INSERT INTO audit(time,client,tool,outcome) VALUES(?,?,?,?)',
                       (time.time(), client, tool, outcome))
            db.execute('DELETE FROM audit WHERE id NOT IN (SELECT id FROM audit ORDER BY id DESC LIMIT 2000)')

    def history(self, limit=100):
        with self.lock, self.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM audit ORDER BY id DESC LIMIT ?', (max(1, min(500, limit)),))]
