# PyBase

**A backend you extend in Python.**

> Status: pre-alpha. The full README arrives with the first release.

The goal is that `pip install pybase-server`, then `pybase serve`, gives you:

- a REST API generated from collections you define at runtime,
- auth (`_superusers` and auth collections),
- realtime subscriptions over SSE,
- hooks and custom routes written in Python.

## Credits

PyBase reimplements the HTTP API and behavior of [PocketBase](https://pocketbase.io), created by Gani Georgiev, in Python, so clients written for it (including its official JS SDK) work against PyBase unchanged. The filter parser is a port of [fexpr](https://github.com/ganigeorgiev/fexpr), also by Gani Georgiev. PyBase is an independent project and isn't affiliated with or endorsed by PocketBase.

## License

MIT. See [LICENSE](LICENSE). Notices for the ported work are in [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES).
