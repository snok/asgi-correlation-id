import logging
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from fastapi import Request, Response
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient

from asgi_correlation_id.context import correlation_id
from asgi_correlation_id.middleware import FAILED_VALIDATION_MESSAGE, CorrelationIdMiddleware, is_valid_uuid4
from tests.conftest import (
    TRANSFORMER_VALUE,
    default_app,
    generator_app,
    no_validator_or_transformer_app,
    transformer_app,
    update_request_header_app,
)

if TYPE_CHECKING:
    from starlette.websockets import WebSocket

logger = logging.getLogger('asgi_correlation_id')

apps = [default_app, update_request_header_app, no_validator_or_transformer_app, transformer_app, generator_app]

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize('app', [default_app, no_validator_or_transformer_app, generator_app])
async def test_returned_response_headers(app):
    """
    We expect our request id header to be returned back to us.
    """

    @app.get('/test', status_code=200)
    async def test_view() -> dict:
        logger.debug('Test view')
        return {'test': 'test'}

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        # Check we get the right headers back
        correlation_id = uuid4().hex
        response = await client.get('test', headers={'X-Request-ID': correlation_id})
        assert response.headers['X-Request-ID'] == correlation_id

        # And do it one more time, jic
        second_correlation_id = uuid4().hex
        second_response = await client.get('test', headers={'X-Request-ID': second_correlation_id})
        assert second_response.headers['X-Request-ID'] == second_correlation_id

        # Then try without specifying a request id
        third_response = await client.get('test')
        assert third_response.headers['X-Request-ID'] not in [correlation_id, second_correlation_id]


@pytest.mark.parametrize('app', [update_request_header_app])
async def test_update_request_header(app):
    """
    We expect the middleware to update the request header with the request ID
    value.
    """

    @app.get('/test', status_code=200)
    async def test_view(request: Request) -> dict:
        logger.debug('Test view')
        return {'correlation_id': request.headers.get('X-Request-ID')}

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        # Check for newly generated request ID in the request header if none
        # was initially provided.
        response = await client.get('test')
        assert is_valid_uuid4(response.json()['correlation_id'])

        # Check for newly generated request ID in the request header if it
        # initially contains an invalid value.
        response = await client.get('test', headers={'X-Request-ID': 'invalid'})
        assert is_valid_uuid4(response.json()['correlation_id'])

        # Check for our request ID value in the request header.
        correlation_id = uuid4().hex
        response = await client.get('test', headers={'X-Request-ID': correlation_id})
        assert response.json()['correlation_id'] == correlation_id


bad_uuids = [
    'test',
    'bad-uuid',
    '1x' * 16,  # len of uuid is 32
    uuid4().hex[:-1] + 'x',
]


@pytest.mark.parametrize('value', bad_uuids)
@pytest.mark.parametrize('app', [default_app, transformer_app, generator_app])
async def test_non_uuid_header(caplog, value, app):
    """
    We expect the middleware to ignore our request ID and log a warning
    when the request ID we pass doesn't correspond to the uuid4 format.
    """

    @app.get('/test', status_code=200)
    async def test_view() -> dict:
        logger.debug('Test view')
        return {'test': 'test'}

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('test', headers={'X-Request-ID': value})
        new_value = response.headers['X-Request-ID']
        assert new_value != value
        assert caplog.messages[0] == FAILED_VALIDATION_MESSAGE.replace('%s', new_value)


@pytest.mark.parametrize('app', apps)
async def test_websocket_request(caplog, app):
    """
    We expect websocket requests to not be handled.
    This test could use improvement.
    """

    @app.websocket_route('/ws')
    async def websocket(websocket: 'WebSocket'):
        # Check we get the right headers back
        assert websocket.headers.get('x-request-id') is not None

        await websocket.accept()
        await websocket.send_json({'msg': 'Hello WebSocket'})
        await websocket.close()

    client = TestClient(app)
    with client.websocket_connect('/ws') as ws:
        ws.receive_json()
        assert caplog.messages == []


@pytest.mark.parametrize('app', apps)
async def test_multiple_headers_same_name(caplog, app):
    """
    The middleware should not change the headers that were set in the response and return all of them as it is.
    """

    @app.get('/multiple_headers_same_name')
    async def multiple_headers_response() -> Response:
        response = Response(status_code=204)
        response.set_cookie('access_token_cookie', 'test-access-token')
        response.set_cookie('refresh_token_cookie', 'test-refresh-token')
        return response

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('multiple_headers_same_name')
        assert response.headers['set-cookie'].find('access_token_cookie') != -1
        assert response.headers['set-cookie'].find('refresh_token_cookie') != -1


async def test_no_validator():
    async with AsyncClient(
        transport=ASGITransport(app=no_validator_or_transformer_app), base_url='http://test'
    ) as client:
        response = await client.get('test', headers={'X-Request-ID': 'bad-uuid'})
        assert response.headers['X-Request-ID'] == 'bad-uuid'


async def test_custom_transformer():
    cid = uuid4().hex
    async with AsyncClient(transport=ASGITransport(app=transformer_app), base_url='http://test') as client:
        response = await client.get('test', headers={'X-Request-ID': cid})
        assert response.headers['X-Request-ID'] == cid * 2


async def test_custom_generator():
    async with AsyncClient(transport=ASGITransport(app=generator_app), base_url='http://test') as client:
        response = await client.get('test', headers={'X-Request-ID': 'bad-uuid'})
        assert response.headers['X-Request-ID'] == TRANSFORMER_VALUE


def test_is_valid_uuid4():
    # Standard UUIDv4 strings
    assert is_valid_uuid4('3758c31e-1177-4540-ba33-0109c405579a') is True
    assert is_valid_uuid4('9e6454c4-21d5-4e4a-a66a-b28f15576414') is True
    assert is_valid_uuid4('9e6454c421d54e4aa66ab28f15576414') is True
    # Nginx-style 16 random bytes as hex (not strictly UUIDv4, but should be accepted)
    assert is_valid_uuid4('c10f7ebebd95e5bb8749430d3485370c') is True
    # All zeros (accepted by loose check)
    assert is_valid_uuid4('00000000000000000000000000000000') is True
    # Invalid strings
    assert is_valid_uuid4('foo') is False
    assert is_valid_uuid4('9e6454c4-21d5-4e4a-a66a-b28f15576414-1') is False


@pytest.mark.parametrize('fail', [False, True])
async def test_restore_outer_correlation_id(fail):
    outer_id = uuid4().hex

    async def app(scope, receive, send):
        assert correlation_id.get() != outer_id
        if fail:
            raise RuntimeError('test failure')
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})

    transport = ASGITransport(app=CorrelationIdMiddleware(app))
    token = correlation_id.set(outer_id)
    try:
        async with AsyncClient(transport=transport, base_url='http://test') as client:
            if fail:
                with pytest.raises(RuntimeError, match='test failure'):
                    await client.get('/')
            else:
                response = await client.get('/')
                assert response.headers['X-Request-ID'] != outer_id
            assert correlation_id.get() == outer_id
    finally:
        correlation_id.reset(token)
