// Output sinks. Everything the CLI prints goes through here so tests can
// capture stdout and stderr in-process (the Python tests use redirect_stdout).

/** @type {{out: (s: string) => void, err: (s: string) => void}} */
const sinks = {
  out: (s) => process.stdout.write(s),
  err: (s) => process.stderr.write(s),
};

/** print(...) to stdout */
export function print(text = '') {
  sinks.out(`${text}\n`);
}

/** print(..., file=sys.stderr) */
export function eprint(text = '') {
  sinks.err(`${text}\n`);
}

/** Replace the sinks (tests). Returns a function that restores the previous ones. */
export function setSinks(out, err) {
  const prev = { ...sinks };
  sinks.out = out;
  sinks.err = err;
  return () => {
    sinks.out = prev.out;
    sinks.err = prev.err;
  };
}
