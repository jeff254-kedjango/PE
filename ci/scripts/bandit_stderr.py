"""What bandit wrote to stderr, without the repetition and without losing a line (ci/security.sh sast, step sast-bandit).

    python3 ci/scripts/bandit_stderr.py <bandit.stderr.log>

bandit reads everything after `# nosec` up to the next `#` as a list of rule ids or names. Until 2026-12-07 the project's
comments were `# nosec B###: reason`, so every WORD of every reason was tried as a rule name and refused with one line each
(since then the form is `# nosec B###  # reason`, enforced by nosec_gate.py, and the count below is expected to be 0 — a
non-zero count means a comment bandit is parsing words of):

    [manager] WARNING Test in comment: <word> is not a test name or id, ignoring

— several thousand identical-looking lines per scan, among which any other message is lost. This prints

  * ONE line for those: how many, how many distinct words, and where all of them are (the file given, kept whole);
  * every OTHER line of stderr in full, unchanged, in its order (bandit's own errors, files it could not parse,
    `nosec encountered (B###), but no failed test`, …).

Nothing is filtered out of the record: the file holds every line. It does not judge and always exits 0 — the ratchet
(ratchet.py) and the suppression audit (nosec_gate.py) decide. (A reason word that IS a rule name is not refused by
bandit: it silently widens the suppression. That is not visible on stderr at all; `# nosec B### # reason` — a second
`#` before the reason — ends the id list and avoids both.)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

PARSER = re.compile(r"^\[manager\]\s+WARNING\s+Test in comment: (.*) is not a test name or id, ignoring$")


def summarize(text: str) -> tuple[list[str], int, int]:
    """(the other lines, number of parser warnings, number of distinct words in them)."""
    other, words = [], []
    for line in text.splitlines():
        m = PARSER.match(line)
        if m:
            words.append(m.group(1))
        elif line.strip():
            other.append(line)
    return other, len(words), len(set(words))


def main() -> int:
    path = Path(sys.argv[1])
    try:
        text = path.read_text(errors="replace")
    except OSError as exc:
        print(f"bandit stderr: {path} cannot be read ({type(exc).__name__}) — nothing of bandit's stderr is shown")
        return 0
    other, n, distinct = summarize(text)
    for line in other:
        print(line)
    print(f"bandit stderr: {n} parser warning(s) `Test in comment: <word> is not a test name or id, ignoring` "
          f"({distinct} distinct word(s) of `# nosec` reasons, each refused as a rule name — no effect on what is "
          f"suppressed); {len(other)} other line(s), shown above in full. Every line: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
