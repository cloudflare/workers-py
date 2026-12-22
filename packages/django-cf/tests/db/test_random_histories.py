"""Random interleavings of three connections, compared with a plain dict after every step."""

import random

import pytest

from django_cf.db import dbapi

from .sqlite_driver import SQLiteDriver


class Client:
    def __init__(self, driver):
        self.driver = driver
        self.reset()

    def reset(self):
        self.conn = dbapi.connect(self.driver)
        self.undo_to = None
        self.savepoints = []
        self.lost = False

    @property
    def in_transaction(self):
        return not self.conn.autocommit


class History:
    """`rows` is what the table must hold; `writer` is the client whose transaction holds the lock."""

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.driver = SQLiteDriver()
        self.driver.lock_timeout = 0
        self.driver.pause = lambda seconds: None
        self.clients = [Client(self.driver) for _ in range(3)]
        self.clients[0].conn.cursor().execute(
            "CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT UNIQUE)"
        )
        self.rows, self.writer, self.expired = {}, None, False

    def step(self):
        client = self.random.choice(self.clients)
        actions = [self.write] * 12
        if client.in_transaction:
            actions += [self.savepoint, self.savepoint_rollback] * 3 + [
                self.commit,
                self.rollback,
                self.abandon,
            ]
        else:
            actions += [self.begin] * 3
        if self.writer:
            actions.append(self.expire)
        self.random.choice(actions)(client)
        assert dict(self.driver.run_read("SELECT id, v FROM t", [])[1]) == self.rows

    def begin(self, client):
        client.conn.set_autocommit(False)

    def write(self, client):
        key, value = self.random.randrange(6), f"v{self.random.randrange(8)}"
        after = dict(self.rows)
        kind = self.random.choice(["insert", "update", "delete", "upsert", "shift"])
        if client is not self.writer and self.writer and self.expired:
            after = dict(self.writer.undo_to)
        base = dict(after)
        if kind == "insert":
            sql, valid = (
                f"INSERT INTO t VALUES ({key}, '{value}')",
                key not in after and value not in after.values(),
            )
            after[key] = value
        elif kind == "update":
            sql = f"UPDATE t SET v = '{value}' WHERE id = {key}"
            valid = key not in after or value not in [
                v for k, v in after.items() if k != key
            ]
            if key in after:
                after[key] = value
        elif kind == "delete":
            sql, valid = f"DELETE FROM t WHERE id <= {key}", True
            after = {k: v for k, v in after.items() if k > key}
        elif kind == "upsert":
            sql = f"INSERT INTO t VALUES ({key}, '{value}') ON CONFLICT (id) DO UPDATE SET v = excluded.v"
            valid = value not in [v for k, v in after.items() if k != key]
            after[key] = value
        else:
            sql, valid = "UPDATE t SET id = id + 100, v = v || '+' WHERE id < 100", True
            valid = (
                not any(k + 100 in after for k in after if k < 100)
                and len({v + "+" if k < 100 else v for k, v in after.items()})
                == len(after)
                and not any(
                    v + "+" in after.values() for k, v in after.items() if k < 100
                )
            )
            after = {
                k + 100 if k < 100 else k: v + "+" if k < 100 else v
                for k, v in after.items()
            }

        if client.lost or (self.writer not in (None, client) and not self.expired):
            with pytest.raises(
                dbapi.OperationalError, match="rolled back" if client.lost else "locked"
            ):
                client.conn.cursor().execute(sql)
            return
        if self.writer not in (None, client):
            self.writer.lost = True
            self.writer, self.expired = None, False
            self.rows = base
        if not valid:
            with pytest.raises(dbapi.IntegrityError):
                client.conn.cursor().execute(sql)
            return
        client.conn.cursor().execute(sql)
        if client.in_transaction and self.writer is None:
            self.writer, client.undo_to = client, base
            client.savepoints = [(name, base) for name, _ in client.savepoints]
        if self.writer is client:
            self.expired = False
        self.rows = after

    def savepoint(self, client):
        name = f"s{self.random.random()}"
        client.conn.savepoint(name)
        client.savepoints.append((name, dict(self.rows)))

    def savepoint_rollback(self, client):
        if client.savepoints and self.writer is client:
            position = self.random.randrange(len(client.savepoints))
            name, rows = client.savepoints[position]
            client.conn.savepoint_rollback(name)
            # Replaying undo rows renews the lease; having none to replay does not.
            self.expired = self.driver.run_read(
                "SELECT expires = 0 FROM _dcf_lock", []
            )[1] == [(1,)]
            del client.savepoints[position + 1 :]
            self.rows = dict(rows)

    def finish(self, client):
        if self.writer is client:
            self.writer, self.expired = None, False

    def commit(self, client):
        if client.lost:
            with pytest.raises(dbapi.OperationalError, match="rolled back"):
                client.conn.commit()
            self.rollback(client)
            return
        client.conn.set_autocommit(True)
        self.finish(client)
        client.reset()

    def rollback(self, client):
        client.conn.rollback()
        client.conn.set_autocommit(True)
        if self.writer is client:
            self.rows = dict(client.undo_to)
        self.finish(client)
        client.reset()

    def abandon(self, client):
        """The Worker dies: its connection is gone, but the writer stays until its lease is up."""
        if self.writer is client:
            self.clients[self.clients.index(client)] = Client(self.driver)
        else:
            client.reset()

    def expire(self, client):
        self.driver.run_batch([("UPDATE _dcf_lock SET expires = 0", [])])
        self.expired = True


@pytest.mark.parametrize("seed", range(60))
def test_random_history(seed):
    history = History(seed)
    for _ in range(150):
        history.step()
