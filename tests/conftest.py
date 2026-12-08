"""
Fixtures for every test: nothing is ever downloaded and no connection is opened. A test that needs
the download step turns it on and replaces the function that would reach the network.

@author Cristian Encarnacion
"""
import socket

import pytest

from auditor.resources import ENV_FETCH
from auditor.resources import downloader as obtain_module


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(url, limit, timeout=0.0):
        raise AssertionError(f"a test tried to download {url}")

    def no_connection(*args, **kwargs):
        raise AssertionError("a test tried to open a network connection")

    monkeypatch.setenv(ENV_FETCH, "0")
    monkeypatch.setattr(obtain_module, "http_get", refuse)
    monkeypatch.setattr(socket.socket, "connect", no_connection)
