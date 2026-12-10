"""Fixture comuni: impianto simulato, server MCP in memoria e finto servizio KNX IoT."""

import pytest
from knx_api import BASE_URL, TOKEN, FakeKnxApi

from aura.config import KnxSettings, Settings
from aura.fake_gateway import FakeGateway
from aura.knx_client import KnxApiClient
from aura.knx_gateway import KnxIotGateway
from aura.server import build_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def gateway():
    return FakeGateway.with_demo_data()


@pytest.fixture
def server(gateway):
    return build_server(gateway)


@pytest.fixture
def knx_api():
    return FakeKnxApi.with_kit()


@pytest.fixture
def knx_settings():
    return Settings(backend="knx", knx=KnxSettings(base_url=BASE_URL, access_token=TOKEN))


@pytest.fixture
def make_knx_gateway(knx_api):
    def make(settings: Settings) -> KnxIotGateway:
        client = KnxApiClient(settings.knx, transport=knx_api.transport())
        return KnxIotGateway(settings, client=client)

    return make


@pytest.fixture
def knx_gateway(make_knx_gateway, knx_settings):
    return make_knx_gateway(knx_settings)
