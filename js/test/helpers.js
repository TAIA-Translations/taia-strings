// Shared test plumbing: the fixtures, a fake server per test, and an in-process CLI runner
// (the counterpart of tests/conftest.py).

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { main } from '../src/cli.js';
import { setSinks } from '../src/io.js';
import { FakeTaia } from './fake_taia.js';

export const FIXTURES = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../fixtures');
export const API_KEY = 'test-api-key';
export const PROJECT_ID = 'proj-1';

export function tmpDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'taia-strings-js-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** A throwaway copy of a shared fixture tree; the originals are never touched. */
export function copyFixture(t, name, into = null) {
  const dest = path.join(into ?? tmpDir(t), name.replace(/\//g, '-'));
  fs.cpSync(path.join(FIXTURES, name), dest, { recursive: true });
  return dest;
}

export function writeJson(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(data), 'utf-8');
}

export function readJson(file) {
  return JSON.parse(fs.readFileSync(file, 'utf-8'));
}

/** `JSON.parse` keeps a key order that is only meaningful for non-numeric keys. */
export function keysOf(file) {
  return Object.keys(readJson(file));
}

export async function startFake(t, apiKey = API_KEY) {
  const fake = new FakeTaia(apiKey);
  await fake.start();
  t.after(() => fake.stop());
  return fake;
}

export class CliResult {
  constructor(exitCode, stdout, stderr) {
    this.exitCode = exitCode;
    this.stdout = stdout;
    this.stderr = stderr;
  }

  json() {
    return JSON.parse(this.stdout);
  }
}

/**
 * Run the CLI in-process with `env` (not process.env) and an optional working directory.
 * @returns {Promise<CliResult>}
 */
export async function runCli(argv, env, { cwd = null } = {}) {
  let out = '';
  let err = '';
  const restore = setSinks(
    (s) => {
      out += s;
    },
    (s) => {
      err += s;
    },
  );
  const before = process.cwd();
  if (cwd !== null) process.chdir(cwd);
  try {
    const code = await main(argv, env);
    return new CliResult(code, out, err);
  } finally {
    process.chdir(before);
    restore();
  }
}

/**
 * The standard scene: a docusaurus fixture copy, a fake server, the env a CI job sets.
 * @returns {Promise<{repo: string, fake: FakeTaia, env: Record<string, string>, run: Function}>}
 */
export async function scene(t, { fixture = 'docusaurus' } = {}) {
  const fake = await startFake(t);
  const root = tmpDir(t);
  const repo = path.join(root, 'repo');
  fs.cpSync(path.join(FIXTURES, fixture), repo, { recursive: true });
  const env = {
    TAIA_API_KEY: API_KEY,
    TAIA_PROJECT_ID: PROJECT_ID,
    TAIA_BASE_URL: fake.baseUrl,
    TAIA_STRINGS_DIR: repo,
  };
  const run = (argv, envOverride = {}, opts = {}) => runCli(argv, { ...env, ...envOverride }, opts);
  return { repo, fake, env, run, root };
}

/** A cwd holding a taia-strings.toml (the file is read from the working directory). */
export function cwdWithToml(t, toml) {
  const cwd = tmpDir(t);
  if (toml !== null) fs.writeFileSync(path.join(cwd, 'taia-strings.toml'), toml, 'utf-8');
  return cwd;
}

export const en = (repo) => path.join(repo, 'i18n', 'en', 'code.json');
export const archivePosts = (fake) =>
  fake.requestLog.filter(([m, p]) => m === 'POST' && p.endsWith('/keys/archive')).map(([, , b]) => b);
export const keyGets = (fake) => fake.requestLog.filter(([m, p]) => m === 'GET' && p.includes('/keys'));

/** Plain-object view of a parsed request body (Maps become objects) for assert.deepEqual. */
export function plain(v) {
  if (v instanceof Map) return Object.fromEntries([...v].map(([k, x]) => [k, plain(x)]));
  if (Array.isArray(v)) return v.map(plain);
  return v;
}

export function seedServer(fake, keys) {
  fake.addJob(PROJECT_ID, 'de');
  for (const k of keys) fake.setTranslation(PROJECT_ID, k, 'de', `de:${k}`);
}

export { assert };
