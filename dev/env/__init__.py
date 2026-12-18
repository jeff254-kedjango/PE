"""PE/dev/env — the local development environment in one command.

    PE/dev/env/doctor.sh       READ-ONLY diagnosis of the three databases (runtime credentials are enough)
    PE/dev/env/upgrade.sh      provision roles → twin → commerce → weespas → grants → doctor   (safe to re-run)

`python -m PE.dev.env {doctor,upgrade}` is the same thing. README.md here is the runbook ("the migration failed —
what to run"). Nothing in this package ever prints a credential, connects anywhere but the URLs it was given, or
runs against a production setting.
"""
EXIT_OK, EXIT_FINDINGS, EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED = 0, 1, 2, 3, 4
