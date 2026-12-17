"""Safety checks for the integration tests that use Postgres.

The integration fixture drops and recreates every table, so it must only ever touch a
throwaway database on this machine. Never Railway, never the demo database.
"""

from urllib.parse import urlparse

DEFAULT_TEST_DB_URL = "postgresql://opsfin:opsfin@localhost:5432/opsfin_test"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def unsafe_reason(url):
    """Why this URL must not be used for integration tests, or None if it is safe."""
    parsed = urlparse(url)
    if parsed.hostname not in LOCAL_HOSTS:
        return f"host {parsed.hostname!r} is not local; integration tests only run on localhost"
    dbname = parsed.path.lstrip("/")
    if not dbname.endswith("_test"):
        return (f"database {dbname!r} does not end in _test; the tests drop every table, "
                "so they only run on a database made for them")
    return None
