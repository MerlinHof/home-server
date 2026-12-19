# Support modules

`server_manager.py` remains the single command-line entry point. Focused implementation details live here so the entry point stays readable without turning the project into a framework.

| File | Responsibility |
|---|---|
| `monitoring.py` | SQLite schema, access-log ingestion, health/outage reconstruction and historical queries |
| `privileged_helper.py` | Root-owned, fixed-action bridge for updates and service restarts; no arbitrary commands or arguments |

These files are required source files. Keep the entire `support/` folder beside `server_manager.py` when moving or restoring the Server folder. The installer validates both modules before changing system services.
