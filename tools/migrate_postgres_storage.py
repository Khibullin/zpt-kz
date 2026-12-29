"""One-off, verified migration between the owner's two Render databases.

Run from the existing web shell. Target URL is read without echo. The source
is frozen for writes until cutover; any failure restores its write setting.
Neither database, application row nor media file is deleted by this script.
"""
import argparse
import getpass
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
from psycopg import sql


def canonical_index(definition):
    """Normalize PostgreSQL's equivalent varchar-array to text-array casts.

    Some minor versions deparse a cast of the whole constant array; newer
    versions deparse the exact same cast on each constant element. Keep every
    index name, operator, column and literal unchanged.
    """
    literal = r"'(?:[^']|'')*'::character varying"
    pattern = r"\(ARRAY\[(" + literal + r"(?:,\s*" + literal + r")*)\]\)::text\[\]"
    return re.sub(pattern, lambda match: 'ARRAY[' + re.sub(
        '(' + literal + ')', r'(\1)::text', match.group(1)) + ']', definition)

def pg_environment(url):
    parsed = urlsplit(url)
    env = os.environ.copy()
    env.update(PGHOST=parsed.hostname, PGPORT=str(parsed.port or 5432),
               PGUSER=unquote(parsed.username or ''),
               PGPASSWORD=unquote(parsed.password or ''),
               PGDATABASE=unquote(parsed.path.lstrip('/')),
               PGSSLMODE=parse_qs(parsed.query).get('sslmode', ['prefer'])[0])
    return env


def manifest(conn):
    result = {'tables': {}, 'sequences': {}, 'constraints': [], 'indexes': []}
    tables = conn.execute("SELECT schemaname, tablename FROM pg_tables WHERE "
                          "schemaname NOT IN ('pg_catalog','information_schema') "
                          "ORDER BY 1,2").fetchall()
    for schema, table in tables:
        # Sort small row fingerprints on the server; the client cursor never
        # buffers the full table or private document content.
        statement = sql.SQL('SELECT md5(row_to_json(t)::text) FROM {}.{} t ORDER BY 1').format(
            sql.Identifier(schema), sql.Identifier(table))
        digest, count = hashlib.sha256(), 0
        with conn.cursor(name='migration_rows') as rows:
            rows.execute(statement)
            for values in iter(lambda: rows.fetchmany(500), []):
                for (fingerprint,) in values:
                    digest.update(fingerprint.encode('ascii'))
                    count += 1
        result['tables'][schema + '.' + table] = [count, digest.hexdigest()]
    sequences = conn.execute("SELECT schemaname, sequencename FROM pg_sequences ORDER BY 1,2").fetchall()
    for schema, name in sequences:
        result['sequences'][schema + '.' + name] = list(conn.execute(sql.SQL(
            'SELECT last_value,is_called FROM {}.{}').format(
                sql.Identifier(schema), sql.Identifier(name))).fetchone())
    result['constraints'] = conn.execute("SELECT n.nspname,c.relname,k.conname,pg_get_constraintdef(k.oid),k.convalidated "
        "FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema') ORDER BY 1,2,3").fetchall()
    result['indexes'] = [(*row[:3],canonical_index(row[3])) for row in conn.execute(
        "SELECT schemaname,tablename,indexname,indexdef FROM pg_indexes "
        "WHERE schemaname NOT IN ('pg_catalog','information_schema') ORDER BY 1,2,3").fetchall()]
    return result


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-host', required=True)
    parser.add_argument('--target-host', required=True)
    options = parser.parse_args()
    source_url = os.environ['DATABASE_URL']
    target_url = getpass.getpass('Target internal database URL (hidden): ')
    if urlsplit(source_url).hostname.split('.')[0] != options.source_host:
        raise RuntimeError('Unexpected source database')
    if urlsplit(target_url).hostname != options.target_host:
        raise RuntimeError('Expected the new internal target hostname')
    report = Path('/tmp/zpt-storage-migration-verification.json')
    frozen = False
    with psycopg.connect(source_url, autocommit=True) as control:
        database = control.execute('SELECT current_database()').fetchone()[0]
        previous = control.execute("SELECT unnest(coalesce(setconfig,ARRAY[]::text[])) FROM pg_db_role_setting "
            "WHERE setdatabase=(SELECT oid FROM pg_database WHERE datname=current_database()) AND setrole=0").fetchall()
        if any(v[0].startswith('default_transaction_read_only=') for v in previous):
            raise RuntimeError('Source already has a database read-only override; inspect first')
        with psycopg.connect(target_url) as target:
            if target.execute("SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')").fetchone()[0]:
                raise RuntimeError('Target is not empty; refusing to overwrite')
            if target.execute('SELECT count(*) FROM pg_largeobject_metadata').fetchone()[0]:
                raise RuntimeError('Target contains large objects')
        try:
            print('Freezing source writes and reconnecting application sessions', flush=True)
            control.execute(sql.SQL('ALTER DATABASE {} SET default_transaction_read_only=on').format(sql.Identifier(database)))
            frozen = True
            control.execute('SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=current_database() AND usename=current_user AND pid<>pg_backend_pid()').fetchall()
            print('Copying all schema, rows, indexes and sequences', flush=True)
            with tempfile.TemporaryFile() as dump_error, tempfile.TemporaryFile() as restore_error:
                dump = subprocess.Popen(['pg_dump','--format=custom','--no-owner','--no-privileges'],
                    env=pg_environment(source_url), stdout=subprocess.PIPE, stderr=dump_error)
                restore = subprocess.run(['pg_restore','--exit-on-error','--clean','--if-exists','--no-owner','--no-privileges',
                    '--dbname',pg_environment(target_url)['PGDATABASE']], env=pg_environment(target_url),
                    stdin=dump.stdout, stdout=subprocess.DEVNULL, stderr=restore_error)
                dump.stdout.close()
                if dump.wait() or restore.returncode:
                    raise RuntimeError('Database copy failed; source will be writable again')
            print('Checking every table, sequence, index and constraint', flush=True)
            with psycopg.connect(source_url) as source, psycopg.connect(target_url) as target:
                before, after = manifest(source), manifest(target)
                if before != after:
                    differences = [key for key in before if before[key] != after[key]]
                    raise RuntimeError('Verification mismatch: ' + ', '.join(differences))
                total = sum(value[0] for value in after['tables'].values())
                report.write_text(json.dumps({'verified':True, 'source_host':options.source_host,
                    'target_host':options.target_host,'row_count':total,'manifest':after},default=str,indent=2))
                report.chmod(0o600)
            print(json.dumps({'verified':True,'tables':len(after['tables']),'rows':total,
                'sequences':len(after['sequences']),'indexes':len(after['indexes']),
                'constraints':len(after['constraints']),'source_read_only':True}),flush=True)
            frozen = False  # Deliberately retain read-only until verified cutover.
        finally:
            if frozen:
                control.execute(sql.SQL('ALTER DATABASE {} RESET default_transaction_read_only').format(sql.Identifier(database)))
                control.execute('SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=current_database() AND usename=current_user AND pid<>pg_backend_pid()').fetchall()
                print('Source write setting restored after failure',flush=True)


if __name__ == '__main__':
    try:
        run()
    except Exception as error:
        print('Migration stopped: ' + type(error).__name__ + ': ' + (
            str(error) if isinstance(error, RuntimeError) else 'inspect database operation; connection details withheld'),flush=True)
        sys.exit(1)
