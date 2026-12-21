# Contributing

Thanks for looking at Machinewarden. It's early, so the most useful contribution right now is
telling us how it went.

## Tried it on real equipment?

Please [open a "Tried it on real hardware" issue](../../issues/new?template=hardware_report.md),
whether it worked or not. Knowing which PLCs, protocols and setups people use decides what we build
next. Leave out anything confidential: site names, IP addresses and the like aren't needed.

## Found a bug or have an idea?

Open an issue. For bugs, the output of `machinewarden --version` and `machinewarden check` helps.
For **security problems**, please follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

## Changing the code

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

A few rules keep Machinewarden trustworthy, so pull requests that break them won't be merged:

- **No write path to a PLC** without a human approval step, bounds checks and an audit entry.
- **No tools to start or stop machines, change modes or change PLC programs**, ever.
- **Deny by default.** Anything not listed in the policy stays invisible to the AI.
- **Log before acting.** Every tool call records its decision before it runs.
- **Messages are for people.** Errors say what went wrong and how to fix it, in plain English.

New behaviour needs tests. The simulator (`machinewarden sim`) lets you test without hardware.

For anything bigger than a small fix, please open an issue first so we can agree on the approach.

By contributing, you agree that your contribution is licensed under the Apache-2.0 licence.
