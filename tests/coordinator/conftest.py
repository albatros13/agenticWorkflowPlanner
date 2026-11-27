"""Shared fixtures for the coordinator tests."""
import os
import shutil

import pytest

CHROME_NAMES = ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser')


@pytest.fixture
def chrome():
    """Path of a Chrome or Chromium binary for the browser tests.

    Without one the test is skipped with a visible reason, or fails when ``REQUIRE_BROWSER=1``
    (set in CI), so browser coverage cannot disappear silently."""
    path = next(filter(None, map(shutil.which, CHROME_NAMES)), None)
    if path:
        return path
    message = 'Chrome / Chromium is needed for this browser test (looked for: ' + ', '.join(CHROME_NAMES) + ')'
    if os.getenv('REQUIRE_BROWSER') == '1':
        pytest.fail(message + '; REQUIRE_BROWSER=1 requires it')
    pytest.skip(message)
