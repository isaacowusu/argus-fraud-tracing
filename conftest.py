"""
Shared pytest fixtures for GCB Argus.

The `client` fixture exposes the Flask test client with the app in TESTING mode,
so tests can hit routes like /ussd/callback without spinning up a server.

Note: test_ussd.py sets ARGUS_FIXED_NOW, ARGUS_USSD_GATEWAY_KEY, SECRET_KEY and
ARGUS_DB *before* importing config/db/app, so those are in effect by the time
this fixture builds the client. See the top of test_ussd.py.
"""
import pytest


@pytest.fixture
def client():
    import app as argus_app
    argus_app.app.config["TESTING"] = True
    with argus_app.app.test_client() as c:
        yield c
