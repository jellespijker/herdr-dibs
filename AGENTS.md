# Agent notes

`dibs` shares one person's computers and devices between all their agents, scripts and timers. Read `README.md`, then
`GLOSSARY.md` (use these words, in the code too) and `docs/adr/` (do not go against a decision silently; propose a new one).

- Python 3.11+ standard library only at runtime. Development tools through `uv`.
- `schedule.py` decides who goes next and knows nothing of files or networks. `home.py` keeps the state. `client.py` waits and
  runs. `remote.py` holds the shell scripts that run on other machines; `there.py` and `copy.py` are for inside a job.
- **No real machine names, addresses or logins** in code, tests, documents, pictures or commit messages.
- A program that waits is live for hours: an update must not break jobs that are already running.
- `uv run pytest` starts everything with made-up machines (`tests/conftest.py`); `uv run ruff check .`.
- After a change in the panel: `python3 scripts/picture.py`.
