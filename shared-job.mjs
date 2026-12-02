import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

export function openSharedJobs(path, options = {}) {
  const db = new DatabaseSync(path, options);
  db.exec('PRAGMA busy_timeout = 5000');
  return db;
}

export function readWorkspaces(db) {
  return db.prepare('SELECT workspace, state, value FROM progress ORDER BY workspace').all();
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (!process.argv[2]) throw new Error('Pass the path to the shared fixture database.');
  const db = openSharedJobs(process.argv[2], { readOnly: true });
  try {
    console.log(JSON.stringify(readWorkspaces(db), null, 2));
  } finally {
    db.close();
  }
}
