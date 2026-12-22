"""The access log keeps no search text."""

import logging

import app.main  # noqa: F401 - installs the filter


def test_the_access_log_leaves_out_the_query_string():
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", "/api/devices?search=B99900001", "1.1", 200), None,
    )

    assert logging.getLogger("uvicorn.access").filter(record)
    assert record.getMessage() == '127.0.0.1:1 - "GET /api/devices HTTP/1.1" 200'
