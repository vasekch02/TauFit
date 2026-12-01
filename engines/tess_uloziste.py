#!/usr/bin/env python3
"""Používané checkpointy TESS: navázání výpočtu, kovariance a stav běhu."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path, PurePosixPath
import sqlite3
import sys
import zlib

STORE_NAME = 'mezivysledky.sqlite3'
APP_ID = 0x54455353
SCHEMA = 1


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key_name(name: str) -> str:
    path = PurePosixPath(name)
    if name in ('', '.') or path.is_absolute() or '..' in path.parts or path.as_posix() != name:
        raise ValueError(f'Neplatný název záznamu: {name!r}')
    return name


class Store:
    """One file per TIC/cadence; compressed bytes with per-record validation."""
    def __init__(self, path, writable=False):
        self.path = Path(path).resolve()
        self.writable = writable
        if writable:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, timeout=15)
        else:
            if not self.path.is_file():
                raise FileNotFoundError(self.path)
            self.db = sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True, timeout=15)
        try:
            app = self.db.execute('PRAGMA application_id').fetchone()[0]
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if writable and app == version == 0 and not self.db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                with self.db:
                    self.db.execute('BEGIN IMMEDIATE')
                    self.db.execute('CREATE TABLE entries (name TEXT PRIMARY KEY, sha256 TEXT NOT NULL, payload BLOB NOT NULL) WITHOUT ROWID')
                    self.db.execute(f'PRAGMA application_id={APP_ID}')
                    self.db.execute(f'PRAGMA user_version={SCHEMA}')
            elif app != APP_ID or version != SCHEMA:
                raise ValueError(f'Nepodporovaný formát mezivýsledků: {self.path}')
            if writable:
                self.db.execute('PRAGMA synchronous=FULL')
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def names(self, prefix=''):
        return [r[0] for r in self.db.execute(
            'SELECT name FROM entries WHERE name>=? AND name<? ORDER BY name', (prefix, prefix+'\U0010ffff'))]

    def read(self, name):
        row = self.db.execute('SELECT sha256,payload FROM entries WHERE name=?', (key_name(name),)).fetchone()
        if row is None:
            raise FileNotFoundError(f'{self.path}::{name}')
        try:
            raw = zlib.decompress(row[1])
        except zlib.error as exc:
            raise ValueError(f'Poškozený záznam {self.path}::{name}') from exc
        if fingerprint(raw) != row[0]:
            raise ValueError(f'Kontrolní součet nesouhlasí: {self.path}::{name}')
        return raw

    def write(self, name, raw):
        self.write_many(((name, raw),))

    def write_many(self, records, remove=()):
        if not self.writable:
            raise ValueError('Úložiště je otevřené pouze pro čtení.')
        with self.db:
            for name,raw in records:
                name = key_name(name)
                sha = fingerprint(raw)
                self.db.execute(
                    'INSERT INTO entries VALUES(?,?,?) ON CONFLICT(name) DO UPDATE '
                    'SET sha256=excluded.sha256,payload=excluded.payload '
                    'WHERE entries.sha256<>excluded.sha256 OR entries.payload<>excluded.payload',
                    (name, sha, zlib.compress(raw, 3)))
            self.db.executemany('DELETE FROM entries WHERE name=?', ((key_name(n),) for n in remove))

    def retain(self, names):
        """After success, drop obsolete/intermediate checkpoints and reclaim space."""
        keep = set(names)
        obsolete = set(self.names()) - keep
        if obsolete:
            self.write_many((), remove=obsolete)
            self.db.execute('VACUUM')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True, help='Cesta k mezivysledky.sqlite3')
    p.add_argument('--vypsat', action='store_true', help='Seznam dostupných záznamů (výchozí)')
    p.add_argument('--export', metavar='NAZEV', help='Konkrétní záznam, např. summary.json')
    p.add_argument('--out', type=Path, help='Soubor pro --export; existující nepřepisuje')
    a = p.parse_args(argv)
    if a.vypsat and a.export or bool(a.export) != bool(a.out):
        p.error('Použij --vypsat, nebo --export NAZEV --out SOUBOR.')
    with Store(a.db.expanduser()) as db:
        if not a.export:
            for name in db.names():
                print(name)
        else:
            data = db.read(a.export)
            dest = a.out.expanduser().resolve()
            with dest.open('xb') as f:
                f.write(data)
            print(dest)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as exc:
        print('Chyba: '+str(exc), file=sys.stderr)
        raise SystemExit(1)
