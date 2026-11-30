"""Local web UI for FormPilot (`formpilot serve`).

The server only orchestrates: every decision (validation, gate, approval checks, fill, verification) is made by
the same deterministic package the CLI uses. It binds to 127.0.0.1, makes no network calls and sends no data to
any model.
"""
