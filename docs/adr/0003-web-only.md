# Web dashboard only

Supersedes the CLI parts of [ADR 0001](0001-own-daily-automation-per-runtime.md) and [ADR 0002](0002-web-and-cli-with-filesystem-state.md).

Version 4 removes the CLI, its connection profiles, and its automation registry. Every export and Daily Automation is run from the web dashboard, so the CLI cost about a fifth of the code and three dependencies for a path the project's own deployment never used. With one runtime left, a Daily Automation always uses the web app's own Protect connection, so automations no longer store a connection reference, and the registry no longer needs a lock to keep a second process out. The registry file still records the web connection, so a version 3 build can read a file written by version 4.
