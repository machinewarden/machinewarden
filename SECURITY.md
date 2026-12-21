# Security

Machinewarden sits between AI assistants and industrial equipment, so we take security reports
seriously and would rather hear about a problem privately first.

## Reporting a vulnerability

Please **don't open a public issue** for a security problem. Instead, either:

- use GitHub's **Report a vulnerability** button on the repository's Security tab, or
- email **hello@machinewarden.dev** with "Security" in the subject.

Please include what you found, how to reproduce it, and which version you used
(`machinewarden --version`). We'll reply within three working days, keep you updated while we fix
it, and credit you in the release notes if you'd like.

## What counts

Examples of what we especially want to hear about:

- any way for an AI client to write to a PLC, or to read a tag that isn't in the policy
- any way for an AI client to change or delete audit log entries
- ways around rate limits, bounds checks or the cooldown on proposed changes
- the console or HTTP server exposing data it shouldn't

## Known limits in this version

These are documented and planned, not secret. Please still tell us if you find a way they make
things worse than described:

- OPC UA connections don't yet use encryption or login.
- The audit log is append-only through Machinewarden, but someone with write access to the file can alter it.
- The HTTP connection and the console have no login. Only use them on a trusted network.

## Supported versions

Machinewarden is in early development. Security fixes go into the latest release only.

Machinewarden is an advisory tool, not a safety system. It must never be relied on in place of
machine guarding, interlocks, safety PLCs or your site's lockout procedures.
