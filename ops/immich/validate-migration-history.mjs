import assert from 'node:assert/strict';
import { readdir } from 'node:fs/promises';
import { isAbsolute, join } from 'node:path';
import { Kysely } from 'kysely';
import { FileMigrationProvider, Migrator } from 'kysely/migration';
import { PostgresJSDialect } from 'kysely-postgres-js';
import postgres from 'postgres';

const [mode, migrationFolder] = process.argv.slice(2);
const { PGHOST: socketDirectory } = process.env;
assert.ok(['before', 'after', 'inversion'].includes(mode) && migrationFolder,
  'Usage: node validate-migration-history.mjs <before|after|inversion> <v4.0.0 migration source directory>');
assert.ok(socketDirectory && isAbsolute(socketDirectory), 'Set PGHOST to the isolated fixture socket directory');

let callbacks = 0;
const rejectMigration = () => {
  callbacks++;
  throw new Error('Unexpected migration callback during history validation');
};

const provider = new FileMigrationProvider({
  fs: { readdir },
  path: { join },
  migrationFolder,
  // Keep the exact provider keys while preventing migration bodies from running.
  import: async () => ({ up: rejectMigration, down: rejectMigration }),
});
const names = Object.keys(await provider.getMigrations()).sort();
assert.equal(names.length, 117);
assert.equal(names[66], '1774548649115-AddChecksumAlgorithm.ts');
assert.equal(names[103], '1792568637987-AddAssetOwnerIdUpdateIdIndex');
assert.deepEqual([...names].sort((a, b) => a.localeCompare(b)), names);

const db = new Kysely({
  dialect: new PostgresJSDialect({
    postgres: postgres({
      host: socketDirectory,
      database: 'immich',
      max: 1,
      connection: { default_transaction_read_only: 'on' },
    }),
  }),
});

try {
  const migrator = new Migrator({
    db,
    provider,
    migrationTableName: 'kysely_migrations',
    migrationLockTableName: 'kysely_migrations_lock',
    allowUnorderedMigrations: false,
  });
  const history = await db.selectFrom('kysely_migrations').select('name').execute();
  assert.deepEqual(history.map((row) => row.name).sort(), names.slice(0, 104));

  const result = await migrator.migrateTo(names[103]);
  assert.equal(callbacks, 0);
  if (mode === 'before') {
    assert.match(result.error?.message ?? '', /invalid timestamp [0-9]{13}/);
  } else if (mode === 'inversion') {
    assert.match(result.error?.message ?? '', /expected previously executed migration/);
  } else {
    assert.ifError(result.error);
    assert.deepEqual(result.results, []);
    const status = await migrator.getMigrations();
    assert.equal(status.filter((row) => row.executedAt).length, 104);
    assert.equal(status.filter((row) => !row.executedAt).length, 13);
  }
  console.log(`Kysely history validation matched the expected ${mode} result`);
} finally {
  await db.destroy();
}
