# Security

## Which versions get fixes

For now, security fixes are only on `main`. The newest version on [PyPI](https://pypi.org/project/pybase-io/), 0.3.0, has known serious security flaws, and the fixes are planned for release in v0.4.0. Before you report a hole, please check that it's still there on `main`.

## Report a hole

Please don't open a public issue for it. [Report it privately on GitHub](https://github.com/1sun12/PyBase/security/advisories/new) instead: only the maintainers can read it there.

It helps to know:

- which version you use, and how it's set up (for example, behind which proxy)
- what an attacker can do, and what they need for it, such as an account
- the steps or a script that shows it on a new installation

Please try it only on a PyBase of your own, never on someone else's server.

[Running PyBase](docs/Running.md#known-limits) lists the limits that are already known.
