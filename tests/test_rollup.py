from types import SimpleNamespace

import pytest

from mahnil.rollup import auth_access_secret, app as application


ready = next(
    callback
    for callback in application.events['ready']
    if callback.__module__ == 'mahnil.rollup'
)


def test_ready_registers_public_directories_but_keeps_cms_media_private():
    registered = []
    app = SimpleNamespace(
        settings=SimpleNamespace(
            env='production',
            assets=SimpleNamespace(
                serve=True,
                url='/assets',
                directory='/srv/assets',
            ),
            media=SimpleNamespace(serve=True, url='/media', directory='/srv/media'),
            public=SimpleNamespace(
                serve=True,
                url='/',
                directory='/srv/public',
            ),
        ),
        staticdirectory=lambda *args, **kwargs: registered.append(
            (args, kwargs),
        ),
    )

    ready(app)

    assert [item[0][0] for item in registered] == [
        '/assets',
        '/',
    ]
    assert '/media' not in [item[0][0] for item in registered]


def test_ready_skips_disabled_directories():
    registered = []
    app = SimpleNamespace(
        settings=SimpleNamespace(
            env='production',
            assets=SimpleNamespace(serve=False, url='/assets'),
            media=SimpleNamespace(serve=False, url='/media'),
            public=SimpleNamespace(serve=False, url='/'),
        ),
        staticdirectory=lambda *args, **kwargs: registered.append(args),
    )

    ready(app)

    assert registered == []


def test_development_startup_generates_a_long_access_secret():
    first = auth_access_secret('development', '')
    second = auth_access_secret('test', '')

    assert len(first) >= 32
    assert len(second) >= 32
    assert first != second


def test_production_startup_requires_an_access_secret():
    with pytest.raises(
        RuntimeError,
        match='YHTTP_AUTH_ACCESS_SECRET must be configured in production',
    ):
        auth_access_secret('production', '')


def test_startup_rejects_short_secrets_and_preserves_configured_secret():
    with pytest.raises(RuntimeError, match='at least 32 characters'):
        auth_access_secret('development', 'short')

    configured = 'a-test-secret-that-is-long-enough-for-startup'
    assert auth_access_secret('production', configured) == configured
