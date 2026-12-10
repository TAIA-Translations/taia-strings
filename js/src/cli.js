// Argument parsing and dispatch for the `taia-strings` command
// (port of taia_strings/cli.py).
//
// The argument parser follows Python's argparse closely on purpose, so that the same
// command line does the same thing in both CLIs: `--flag=value`, unambiguous prefixes
// of long options (`--arch` for `--archive-missing`), repeated `--locale`, negative
// numbers as values, the same error text, usage on stderr and exit code 2.

import { VERSION } from './api.js';
import { resolveConfig } from './config.js';
import { TaiaStringsError } from './errors.js';
import { getFormat } from './formats/index.js';
import { HELP } from './help.js';
import { eprint, print } from './io.js';
import { run as pullRun } from './commands/pull.js';
import { run as pullPagesRun } from './commands/pull_pages.js';
import { run as pushRun } from './commands/push.js';
import { run as statusRun } from './commands/status.js';
import { run as translateRun } from './commands/translate.js';
import { excName, pyRepr } from './pyutil.js';

const PROG = 'taia-strings';

// --- option tables (order matters: it is the order argparse lists ambiguous matches) ---

const flag = (flags, dest, def = false) => ({ flags, dest, kind: 'flag', def });
const value = (flags, dest, choices = null) => ({ flags, dest, kind: 'value', def: null, choices });
const THEME_CHOICES = ['skip', 'missing', 'all'];

const HELP_OPT = { flags: ['-h', '--help'], dest: null, kind: 'help' };
const GLOBAL = [
  value(['--api-key'], 'apiKey'),
  value(['--project'], 'project'),
  value(['--base-url'], 'baseUrl'),
  value(['--dir'], 'dir'),
];
const FORMAT = [value(['--format'], 'format'), value(['--path'], 'path')];
const LOCALE = { flags: ['--locale'], dest: 'locale', kind: 'append', def: null };

/** @type {Record<string, Array<any>>} */
const COMMANDS = {
  push: [
    HELP_OPT,
    ...GLOBAL,
    ...FORMAT,
    value(['--source-locale'], 'sourceLocale'),
    { flags: ['--chunk-size'], dest: 'chunkSize', kind: 'int', def: 1000 },
    flag(['--dry-run'], 'dryRun'),
    flag(['--allow-skipped'], 'allowSkipped'),
    value(['--theme'], 'theme', THEME_CHOICES),
    flag(['--include-theme'], 'includeTheme', null),
    flag(['--include-stale'], 'includeStale', null),
    flag(['--archive-missing'], 'archiveMissing', null),
    flag(['--no-archive-missing'], 'noArchiveMissing'),
    flag(['--force-archive'], 'forceArchive'),
    flag(['--json'], 'json'),
  ],
  pull: [
    HELP_OPT,
    ...GLOBAL,
    ...FORMAT,
    LOCALE,
    flag(['--preview'], 'preview'),
    flag(['--full'], 'full'),
    flag(['--dry-run'], 'dryRun'),
    value(['--theme'], 'theme', THEME_CHOICES),
    flag(['--include-theme'], 'includeTheme', null),
    flag(['--include-stale'], 'includeStale', null),
    flag(['--complete-locales-only'], 'completeLocalesOnly', null),
    flag(['--json'], 'json'),
  ],
  translate: [HELP_OPT, ...GLOBAL, LOCALE, value(['--engine'], 'engine'), flag(['--json'], 'json')],
  status: [HELP_OPT, ...GLOBAL, LOCALE, flag(['--json'], 'json')],
};
const MAIN_OPTS = [HELP_OPT, { flags: ['--version'], dest: null, kind: 'version' }];
const COMMAND_NAMES = ['push', 'pull', 'translate', 'status'];

/** Thrown to stop parsing with an exit code (help, version, usage errors). */
class Exit {
  constructor(code) {
    this.code = code;
  }
}

function usageError(helpKey, prog, message) {
  const usage = `${HELP[helpKey].split('\n\n')[0]}\n`;
  eprint(`${usage}${prog}: error: ${message}`);
  throw new Exit(2);
}

const NEGATIVE_NUMBER = /^-\d+$|^-\d*\.\d+$/;

/**
 * argparse's `_parse_optional`: null for a positional-looking string, otherwise
 * [spec | null, optionString, explicitArg | null].
 */
function classify(arg, options, fail) {
  if (!arg || arg[0] !== '-') return null;
  const byFlag = new Map();
  for (const spec of options) for (const f of spec.flags) byFlag.set(f, spec);
  if (byFlag.has(arg)) return [byFlag.get(arg), arg, null];
  if (arg.length === 1) return null;
  if (arg.includes('=')) {
    const i = arg.indexOf('=');
    const optionString = arg.slice(0, i);
    if (byFlag.has(optionString)) return [byFlag.get(optionString), optionString, arg.slice(i + 1)];
  }
  // abbreviations
  const matches = [];
  if (arg.startsWith('--')) {
    const i = arg.indexOf('=');
    const prefix = i < 0 ? arg : arg.slice(0, i);
    const explicit = i < 0 ? null : arg.slice(i + 1);
    for (const [f, spec] of byFlag) if (f.startsWith(prefix)) matches.push([spec, f, explicit]);
  } else if (arg[1] !== '-') {
    for (const [f, spec] of byFlag) {
      if (f === arg.slice(0, 2)) matches.push([spec, f, arg.slice(2)]);
      else if (f.startsWith(arg)) matches.push([spec, f, null]);
    }
  }
  if (matches.length > 1) {
    fail(`ambiguous option: ${arg} could match ${matches.map((m) => m[1]).join(', ')}`);
  }
  if (matches.length === 1) return matches[0];
  if (NEGATIVE_NUMBER.test(arg)) return null;
  if (arg.includes(' ')) return null;
  return [null, arg, null];
}

/** Python int(str) */
function parseIntArg(text) {
  const t = text.replace(/^[\s\x1c-\x1f\x85]+|[\s\x1c-\x1f\x85]+$/g, '');
  if (!/^[+-]?[0-9]+(?:_[0-9]+)*$/.test(t)) return null;
  return Number(t.replace(/_/g, ''));
}

const display = (spec) => spec.flags.join('/');

/**
 * Parse `argv` against one parser's options.
 * @returns {{ns: Record<string, any>, extras: string[]}}
 */
function parseWith(options, argv, helpKey, prog, { stopAtPositional = false } = {}) {
  const fail = (msg) => usageError(helpKey, prog, msg);

  const ns = {};
  for (const spec of options) {
    if (spec.dest) ns[spec.dest] = spec.def;
  }
  const extras = [];

  // argparse classifies every argument first (and can fail on an ambiguous one) before
  // it runs a single action, so `-h --a` reports the ambiguity, not the help.
  const kinds = [];
  let seenDashDash = false;
  for (const arg of argv) {
    if (seenDashDash) {
      kinds.push(null);
      continue;
    }
    if (arg === '--') {
      seenDashDash = true;
      kinds.push('--');
      continue;
    }
    kinds.push(classify(arg, options, fail));
  }

  let command = null;
  let i = 0;
  while (i < argv.length) {
    const arg = argv[i];
    const k = kinds[i];
    if (k === '--') {
      // argparse (3.11, 3.12) leaves the `--` itself among the unrecognised arguments
      extras.push(arg);
      i++;
      continue;
    }
    if (k === null) {
      // a positional
      if (stopAtPositional) {
        command = { name: arg, rest: argv.slice(i + 1) };
        break;
      }
      extras.push(arg);
      i++;
      continue;
    }
    const [spec, optionString, explicit] = k;
    if (spec === null) {
      extras.push(arg);
      i++;
      continue;
    }
    if (spec.kind === 'help' || spec.kind === 'version') {
      if (explicit !== null) fail(`argument ${display(spec)}: ignored explicit argument ${pyRepr(explicit)}`);
      if (spec.kind === 'help') {
        print(HELP[helpKey].replace(/\n$/, ''));
        throw new Exit(0);
      }
      print(`${PROG} ${VERSION}`);
      throw new Exit(0);
    }
    if (spec.kind === 'flag') {
      if (explicit !== null) fail(`argument ${display(spec)}: ignored explicit argument ${pyRepr(explicit)}`);
      ns[spec.dest] = true;
      i++;
      continue;
    }
    // value, int, append: exactly one argument
    let text;
    if (explicit !== null) {
      text = explicit;
      i++;
    } else {
      if (i + 1 >= argv.length || kinds[i + 1] !== null || argv[i + 1] === '--') {
        fail(`argument ${display(spec)}: expected one argument`);
      }
      text = argv[i + 1];
      i += 2;
    }
    if (spec.kind === 'int') {
      const n = parseIntArg(text);
      if (n === null) fail(`argument ${display(spec)}: invalid int value: ${pyRepr(text)}`);
      ns[spec.dest] = n;
    } else if (spec.kind === 'append') {
      ns[spec.dest] = [...(ns[spec.dest] ?? []), text];
    } else {
      if (spec.choices && !spec.choices.includes(text)) {
        fail(
          `argument ${display(spec)}: invalid choice: ${pyRepr(text)} ` +
            `(choose from ${spec.choices.map(pyRepr).join(', ')})`,
        );
      }
      ns[spec.dest] = text;
    }
  }
  return { ns, extras, command };
}

/**
 * @param {string[]} argv
 * @returns {Record<string, any>} the parsed arguments (`command` names the subcommand)
 */
export function parseArgv(argv) {
  const top = parseWith(MAIN_OPTS, argv, 'main', PROG, { stopAtPositional: true });
  const extras = [...top.extras];
  if (top.command === null) {
    usageError('main', PROG, 'the following arguments are required: command');
  }
  const { name, rest } = top.command;
  if (!COMMAND_NAMES.includes(name)) {
    usageError(
      'main',
      PROG,
      `argument command: invalid choice: ${pyRepr(name)} (choose from ${COMMAND_NAMES.map(pyRepr).join(', ')})`,
    );
  }
  const sub = parseWith(COMMANDS[name], rest, name, `${PROG} ${name}`);
  extras.push(...sub.extras);
  if (extras.length) usageError('main', PROG, `unrecognized arguments: ${extras.join(' ')}`);
  return { command: name, ...sub.ns };
}

/**
 * Run the CLI. Returns the exit code.
 *
 * @param {string[]} argv arguments after the program name
 * @param {Record<string, string | undefined>} [env]
 * @returns {Promise<number>}
 */
export async function main(argv, env = process.env) {
  let args;
  try {
    args = parseArgv(argv);
  } catch (e) {
    if (e instanceof Exit) return e.code;
    throw e;
  }

  try {
    const config = resolveConfig(args, env);
    if (args.command === 'push' || args.command === 'pull') {
      const sourceLocale = args.sourceLocale || config.sourceLocale;
      const fmt = getFormat(
        config.format, config.path, sourceLocale, config.sourcePath, config.includeStale,
        config.pagesOutput, config.frontmatterKeys,
      );
      if (args.command === 'push') return await pushRun(args, config, fmt);
      return fmt.pages ? await pullPagesRun(args, config, fmt) : await pullRun(args, config, fmt);
    }
    if (args.command === 'translate') return await translateRun(args, config);
    return await statusRun(args, config);
  } catch (e) {
    if (e instanceof TaiaStringsError) {
      eprint(`error: ${e.message}`);
      return e.exitCode;
    }
    // Anything that reaches here is a bug, not one of the documented failure modes.
    // Exit 4 is its own code, distinct from 2 (an API failure). Print one line with
    // only the exception's type, never its text: a message could in principle carry
    // the API key. TAIA_STRINGS_TRACEBACK=1 re-raises, for when you need to report it.
    if (env.TAIA_STRINGS_TRACEBACK === '1') throw e;
    eprint(`error: unexpected ${excName(e)}; this is a bug`);
    return 4;
  }
}
