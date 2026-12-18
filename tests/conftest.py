"""Shared test setup.

Decisions are refused until the reviewer enters a name, which the browser then sends as a cookie. Every test
browser carries such a name here, as a real reviewer's browser would; nothing in the app is bypassed. Tests of the
requirement itself remove the cookie.
"""
import sys
from pathlib import Path

import pytest
from flask.testing import FlaskClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TEST_REVIEWER = "Test Reviewer"


class NamedReviewerClient(FlaskClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        import app as appmod
        self.set_cookie(appmod.reviewer_cookie(), TEST_REVIEWER)


@pytest.fixture(autouse=True)
def named_reviewer(monkeypatch):
    import app as appmod
    monkeypatch.setattr(appmod.app, "test_client_class", NamedReviewerClient)
