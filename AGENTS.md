# Installing codex-sqlite-mem for a user

The installed CLI command is `codex-recall`.

When a user gives this repository URL and asks to use its session index, install it on the machine that owns their Codex sessions. From a checkout, run `python3 install.py` (`py -3 install.py` on Windows). This downloads the pinned release, verifies its checksum, indexes local sessions, and installs automatic recall. Rerun the installer to repair the same installation.

Report the index counts and the collection mode printed by setup. If the user has no recorded sessions yet, run the installed CLI with `demo` to verify retrieval in a temporary sample database. The user's conversations stay on their machine.

For development, run `python3 -m unittest discover -s tests` and `python3 scripts/build.py`. Release assets contain only the runtime modules in the build allowlist. Use synthetic session data in examples and tests.
