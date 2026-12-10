// Exceptions that carry their own exit code (port of taia_strings/errors.py).
// `main` in cli.js catches TaiaStringsError and returns `exitCode`, so a new
// failure mode only needs to pick the right subclass here.
//
// The class names matter: `pull` reports a per-locale failure as
// `<ClassName>: <message>`, exactly as the Python CLI does.

export class TaiaStringsError extends Error {
  /** @type {number} */
  exitCode = 1;

  constructor(message) {
    super(message);
    this.name = new.target.name;
  }
}

/** Bad or missing configuration: a flag, an env var, or the TOML file. */
export class ConfigError extends TaiaStringsError {
  exitCode = 1;
}

/** A flag value the CLI refuses before any network call; exit 2 like a bad flag. */
export class UsageError extends TaiaStringsError {
  exitCode = 2;
}

/** The Taia API refused the request, or the network call itself failed. */
export class ApiError extends TaiaStringsError {
  exitCode = 2;

  /**
   * @param {string} message
   * @param {Map<string, any> | null} [payload] the server's JSON error body, when it sent one
   * @param {number | null} [status] HTTP status
   */
  constructor(message, payload = null, status = null) {
    super(message);
    this.status = status;
    this.payload = payload;
  }
}

/** Push succeeded but the server skipped one or more entries (exit 3). */
export class SkippedError extends TaiaStringsError {
  exitCode = 3;
}

/** `--archive-missing` refused to archive most of a project (exit 2). */
export class ArchiveBlockedError extends TaiaStringsError {
  exitCode = 2;
}
