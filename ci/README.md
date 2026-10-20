# Dependency baseline

`constraints.txt` must be captured from the working, post-security-patch Python 3.12 venv.
It is intentionally not supplied from an older package inventory or this build container.

```bash
venv/bin/python deploy/cicd/cicd.py capture-lock --project "$PWD"
```

The command writes exact installed versions, rejects local/VCS packages and refuses to
overwrite an existing lock. It never reads `.env`, changes a package, or restarts a service.
Commit the lock alongside the CI workflows. CI installs all of it, installs the app with
`--no-deps`, runs `pip check`, the complete test suite, frontend tests and runtime build.

These are version pins, not distribution hash pins. Dependency advisories are a separate
workflow; configure it as a required PR status for dependency changes. Do not replace a
post-patch lock with an older SBOM. A lock change is a planned dependency rollout, not an
app-only CD operation.
