import itertools
import re

import pytest

from app import create_app
from config import TestConfig
from extensions import db


_client_ips = itertools.count(1)


@pytest.fixture
def app():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = f"127.0.0.{next(_client_ips)}"
    response = client.get("/login")
    match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
    assert match, "Login form must contain a CSRF token."
    client.csrf_token = match.group(1).decode()
    response = client.post(
        "/login",
        data={
            "csrf_token": client.csrf_token,
            "username": "test-admin",
            "password": "test-password",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    return client


def csrf_token(client, path):
    response = client.get(path)
    match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
    assert match, f"{path} must render a CSRF token."
    return match.group(1).decode()
