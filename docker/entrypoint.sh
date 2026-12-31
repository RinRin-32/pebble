#!/bin/sh
# Run database migrations before starting the service.
#
# Failure is deliberately non-fatal: on a fresh SQLite bootstrap the schema is
# built from metadata and alembic legitimately reports conflicts.  But silence
# is not the same as tolerance -- a rename once left this line invoking a module
# that no longer existed, and every node skipped migrations without a word.
# So the failure is still survivable, and now it is at least audible.
# -P: do not import from the working directory, agents' commands can write there.
if ! /app/.venv/bin/python -P -m pebble.core.storage._migrate; then
    echo "entrypoint: migrations did not complete cleanly (continuing)" >&2
fi

# The health check runs without the container's environment (cleanenv), so it
# finds the folder of the TLS files here.
tls="${PEBBLE_TLS_PEM_DIR:-${TURNSTONE_TLS_PEM_DIR:-${TMPDIR:-/tmp}/turnstone-tls}}"
if ! printf '%s' "$tls" 2>/dev/null > /run/pebble/tls-pem-dir; then
    echo "entrypoint: could not note the TLS folder for the health check (continuing)" >&2
fi

# Execute the actual command
exec "$@"
