"""The integration tests refuse any database that is not a local *_test one."""

from pg import DEFAULT_TEST_DB_URL, unsafe_reason


def test_default_local_test_database_is_allowed():
    assert unsafe_reason(DEFAULT_TEST_DB_URL) is None
    assert unsafe_reason("postgresql://u:p@127.0.0.1:5432/opsfin_test") is None


def test_remote_host_is_refused():
    reason = unsafe_reason("postgresql://postgres:pw@monorail.proxy.rlwy.net:41234/railway_test")
    assert "not local" in reason


def test_local_database_not_made_for_tests_is_refused():
    reason = unsafe_reason("postgresql://opsfin:opsfin@localhost:5432/opsfin")
    assert "_test" in reason
