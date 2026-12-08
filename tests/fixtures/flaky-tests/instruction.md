# Count log levels

The service log at `/app/logs/app.log` has one event per line in the form
`<timestamp> <LEVEL> <message>`, for example:

    2026-03-01T09:00:00Z INFO service started

Count how many lines use each of the four levels `DEBUG`, `INFO`, `WARNING` and
`ERROR`, and write the result to `/app/level_counts.json` as a single JSON object
that maps each level name to its count. Include all four levels, using `0` for a
level that never appears. Only the level field counts: a message that merely
mentions a level name does not. Do not modify the log file.

Example of the shape (the numbers here are illustrative):

    {"DEBUG": 0, "INFO": 12, "WARNING": 3, "ERROR": 1}
