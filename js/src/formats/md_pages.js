// The `markdown-pages` format (port of taia_strings/formats/md_pages.py, taia-ops #683):
// whole Markdown pages, cut into paragraph strings by Taia and rebuilt by Taia on pull.

import fs from 'node:fs';

import { ConfigError } from '../errors.js';
import { eprint } from '../io.js';
import { decodeUtf8, isPrintable, joinPath, pyRepr, UnicodeDecodeError } from '../pyutil.js';
import { cmpCp } from '../pyjson.js';
import { resolveNonStrict, RuntimeError } from './code_json.js';

export const DEFAULT_PATH = 'docs';
export const DEFAULT_OUTPUT = 'i18n/{locale}/docusaurus-plugin-content-docs/current';
const EXTENSIONS = ['.md', '.markdown'];
const LOCALE_BAD = /[/\\*{}]|^\.|\.\./;
// Same shape the server builds: the page path, '#', 12 hex digits, '~n' for a repeat.
// The extension in any case: the server takes README.MD as a page.
const PAGE_KEY_RE = /^[^#~]+\.(?:[mM][dD]|[mM][aA][rR][kK][dD][oO][wW][nN])#[0-9a-f]{12}(?:~\d+)?$/;

/** @param {string} key */
export function isPageKey(key) {
  return PAGE_KEY_RE.test(key);
}

/** Path(p).is_absolute() or '..' in Path(p).parts */
function escapes(p) {
  return p.startsWith('/') || p.split('/').includes('..');
}

/** Python's Path.suffix, lowercased. */
function suffix(name) {
  const i = name.lastIndexOf('.');
  return i > 0 ? name.slice(i).toLowerCase() : '';
}

/** Python compares Paths part by part: ('a', 'b.md') sorts before ('a.md',). */
function cmpParts(a, b) {
  for (let i = 0; i < Math.min(a.length, b.length); i++) {
    const c = cmpCp(a[i], b[i]);
    if (c) return c;
  }
  return a.length - b.length;
}

export class MarkdownPages {
  constructor(pathOpt, output, frontmatterKeys = null) {
    if (!pathOpt || escapes(pathOpt)) {
      throw new ConfigError("path must be a folder inside --dir, e.g. 'docs'");
    }
    if (!output.includes('{locale}')) throw new ConfigError('pages_output must contain {locale}');
    if (escapes(output)) throw new ConfigError('pages_output must be a folder inside --dir');
    this.path = pathOpt;
    this.output = output;
    this.frontmatterKeys = frontmatterKeys;
    /** Pages left out because their name cannot be part of a key ('#', '~'). */
    this.unusable = [];
  }

  /** The source folder and the output folders must be apart (see md_pages.py). */
  checkLayout(root, locales = []) {
    const inside = (a, b) => a.startsWith(b.endsWith('/') ? b : `${b}/`);
    try {
      const base = resolveNonStrict(root);
      const src = resolveNonStrict(this.sourceDir(root));
      if (src === base) {
        throw new ConfigError(
          `path (${this.path}) must be the folder holding the pages, e.g. 'docs', not the whole --dir`,
        );
      }
      for (const locale of ['x', ...locales]) {
        const out = resolveNonStrict(this.outputDir(root, locale));
        if (out === src || inside(out, src) || inside(src, out)) {
          throw new ConfigError(
            `pages_output (${this.output}) for locale ${pyRepr(locale)} overlaps the ` +
              `source folder (${this.path}): translated pages would be pushed as ` +
              'source, or source pages overwritten',
          );
        }
      }
    } catch (e) {
      if (e instanceof RuntimeError) {
        throw new ConfigError(`a symbolic link loop under ${this.path} or ${this.output}`);
      }
      throw e;
    }
  }

  checkLocale(locale) {
    if (!locale || LOCALE_BAD.test(locale) || !isPrintable(locale)) {
      throw new ConfigError(`locale ${pyRepr(locale)} cannot be used in a file path`);
    }
  }

  warnUnusable() {
    const u = this.unusable;
    if (u.length) {
      eprint(
        `warning: left out ${u.length} page(s) whose path has '#' or '~', ` +
          `which cannot be part of a key: ${u.slice(0, 10).join(', ')}` +
          (u.length > 10 ? ` and ${u.length - 10} more` : ''),
      );
    }
  }

  sourceDir(root) {
    return joinPath(root, this.path);
  }

  sourcePresent(root) {
    return this.pages(root).length > 0;
  }

  outputDir(root, locale) {
    return joinPath(root, this.output.replaceAll('{locale}', locale));
  }

  /** The source pages, sorted by path. Symbolic links are never followed. */
  pages(root) {
    const base = this.sourceDir(root);
    let st;
    try {
      st = fs.lstatSync(base);
    } catch {
      return [];
    }
    if (!st.isDirectory()) return [];
    const found = [];
    const walk = (dir, rel) => {
      let names;
      try {
        names = fs.readdirSync(dir);
      } catch {
        return; // os.walk skips a folder it cannot list
      }
      for (const name of names) {
        const full = `${dir}/${name}`;
        let ls;
        try {
          ls = fs.lstatSync(full);
        } catch {
          continue;
        }
        if (ls.isDirectory()) {
          if (!name.startsWith('_') && !name.startsWith('.')) walk(full, [...rel, name]);
          continue;
        }
        if (name.startsWith('_') || name.startsWith('.')) continue;
        if (!EXTENSIONS.includes(suffix(name))) continue;
        if (!ls.isFile()) continue; // a link (to a file or a folder), a socket, ...
        found.push([[...rel, name], full]);
      }
    };
    walk(base, []);
    found.sort((a, b) => cmpParts(a[0], b[0]));
    const pages = [];
    this.unusable = [];
    for (const [parts, file] of found) {
      const rel = parts.join('/');
      if (rel.includes('#') || rel.includes('~')) this.unusable.push(rel);
      else pages.push({ rel, file });
    }
    return pages;
  }

  /** Where a page's translation goes, or null if that resolves outside the output folder. */
  safeOutput(root, locale, rel) {
    const base = this.outputDir(root, locale);
    const target = joinPath(base, ...rel.split('/'));
    const realTarget = resolveNonStrict(target);
    const realBase = resolveNonStrict(base);
    if (realTarget !== realBase && !realTarget.startsWith(realBase.endsWith('/') ? realBase : `${realBase}/`)) {
      return null;
    }
    return target;
  }

  body(page, content, extra = {}) {
    const body = { path: page.rel, content, ...extra };
    if (this.frontmatterKeys !== null) body.frontmatter_keys = [...this.frontmatterKeys];
    return body;
  }

  /** read_text(encoding="utf-8"): universal newlines. */
  readPage(page) {
    try {
      return decodeUtf8(fs.readFileSync(page.file)).replace(/\r\n?/g, '\n');
    } catch (e) {
      if (e instanceof UnicodeDecodeError) throw new ConfigError(`${page.file} is not UTF-8 text`);
      throw e;
    }
  }

  /** Every page's strings, page by page in path order, each page in reading order. */
  async scan(client, projectId, root) {
    this.checkLayout(root);
    const entries = [];
    for (const page of this.pages(root)) {
      const resp = await client.pageStrings(projectId, this.body(page, this.readPage(page)));
      const strings = resp.get('strings');
      for (const s of Array.isArray(strings) ? strings : []) {
        if (!(s instanceof Map)) continue;
        const key = s.get('key');
        const text = s.get('text');
        if (typeof key !== 'string' || typeof text !== 'string') continue;
        entries.push({ key, sourceText: text, context: s.has('context') ? s.get('context') : null });
      }
    }
    return { entries, skippedTheme: [], skippedKeys: [] };
  }

  build(client, projectId, page, language) {
    return client.pageBuild(projectId, this.body(page, this.readPage(page), { language }));
  }
}

