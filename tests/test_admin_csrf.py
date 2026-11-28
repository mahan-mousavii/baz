from copy import deepcopy
from datetime import datetime, timedelta, timezone
from io import BytesIO
from html.parser import HTMLParser
from types import SimpleNamespace
from uuid import uuid4

import pytest
from bddrest import Given
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from mahnil import app as application
from mahnil.cms import admin as cms_admin
from mahnil.cms.admin import FIELD_DEFINITIONS
from mahnil.cms.content import seed_records
from mahnil.cms.storage import MediaStorage
from mahnil.common.models import CMSRecord, MediaAsset


class CsrfInputParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'input' and attributes.get('name') == 'csrf':
            self.values.append(attributes.get('value', ''))


def test_mark_field_error_leaves_fields_unchanged_without_a_message():
    fields = [{'name': 'headline', 'label': 'Headline', 'value': 'Hello'}]
    original = deepcopy(fields)

    cms_admin._mark_field_error(fields, None)

    assert fields == original


def test_media_context_normalizes_invalid_query_page_to_first_page(csrf_app):
    req = SimpleNamespace(
        identity=SimpleNamespace(csrf='test-csrf'),
        query={'page': 'not-a-number', 'search': 'poster'},
    )

    context = cms_admin._media_context(req)

    assert context['page'] == 1
    assert context['has_previous'] is False
    assert context['search'] == 'poster'
    assert context['csrf'] == 'test-csrf'
    assert context['result_count'] == 0
    assert context['assets'] == []


@pytest.fixture
def csrf_app(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "csrf-test.sqlite"}')

    def connect(url=None):
        application.db.engine = engine
        application.db.session.configure(bind=engine)

    monkeypatch.setattr(application.db, 'connect', connect)
    monkeypatch.setattr(application.auth, 'blacklist_has', lambda _: False)
    monkeypatch.setenv('YHTTP_ADMIN_USERNAME', 'csrf-test-admin')
    monkeypatch.setenv('YHTTP_ADMIN_PASSWORD', 'csrf-test-password')
    application.settings |= (
        f"db:\n  url: sqlite:///{tmp_path / 'csrf-test.sqlite'}\n"
        f"mako:\n  modules: {tmp_path / 'mako'}\n"
    )
    application.ready()
    application.db.create_objects()
    with application.db.session() as session:
        with session.begin():
            seed_records(session)

    yield application

    application.db.session.remove()
    application.shutdown()


def _login(csrf_app):
    with Given(
        csrf_app,
        '/admin/login',
        verb='POST',
        form={
            'username': 'csrf-test-admin',
            'password': 'csrf-test-password',
        },
    ) as call:
        assert call.response.status == 303
        # bddrest exposes Set-Cookie attributes with the value; a browser sends
        # only the cookie value on the next request.
        return call.response.cookies['yhttp-accesstoken'].split(';', 1)[0]


def test_file_only_asset_choices_include_files_and_exclude_images(csrf_app):
    file_id = str(uuid4())
    image_id = str(uuid4())
    with csrf_app.db.session() as session:
        with session.begin():
            session.add_all((
                MediaAsset(
                    id=file_id,
                    storage_key=file_id,
                    original_filename='guide.pdf',
                    mime_type='application/pdf',
                    file_size=128,
                    alt_text='',
                    decorative=False,
                ),
                MediaAsset(
                    id=image_id,
                    storage_key=image_id,
                    original_filename='cover.webp',
                    mime_type='image/webp',
                    file_size=256,
                    alt_text='Cover',
                    decorative=False,
                ),
            ))

    with csrf_app.db.session() as session:
        choices = cms_admin._asset_choices(session, file_only=True)

    assert [choice['id'] for choice in choices] == [file_id]


@pytest.mark.parametrize(
    'section', ('home', 'services', 'portfolio', 'resources', 'settings'),
)
def test_editor_get_and_post_routes_match_each_configured_section(
    csrf_app,
    section,
):
    cookie = _login(csrf_app)

    with Given(
        csrf_app,
        f'/admin/{section}',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200

    with Given(
        csrf_app,
        f'/admin/{section}',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': 'invalid', 'action': 'save_draft'},
    ) as call:
        # The real route matched and reached CSRF validation.
        assert call.response.status == 403


@pytest.mark.parametrize('verb', ('GET', 'POST'))
def test_editor_routes_reject_unknown_sections(verb, csrf_app):
    cookie = _login(csrf_app)
    request = {
        'verb': verb,
        'cookies': {'yhttp-accesstoken': cookie},
    }
    if verb == 'POST':
        request['form'] = {'csrf': 'invalid', 'action': 'save_draft'}

    with Given(csrf_app, '/admin/not-a-section', **request) as call:
        assert call.response.status == 404


@pytest.mark.parametrize('missing_variable', (
    'YHTTP_ADMIN_USERNAME',
    'YHTTP_ADMIN_PASSWORD',
))
def test_login_routes_explain_incomplete_admin_configuration(
    csrf_app,
    monkeypatch,
    missing_variable,
):
    monkeypatch.delenv(missing_variable)

    with Given(csrf_app, '/admin/login') as call:
        assert call.response.status == 200
        assert 'Admin access is disabled until' in call.response.text
        assert call.response.headers['cache-control'] == 'no-store'
        assert call.response.headers['x-robots-tag'] == 'noindex, nofollow, noarchive'

    with Given(
        csrf_app,
        '/admin/login',
        verb='POST',
        form={
            'username': 'csrf-test-admin',
            'password': 'csrf-test-password',
        },
    ) as call:
        assert call.response.status == 503
        assert 'Admin access has not been configured.' in call.response.text
        assert call.response.headers['cache-control'] == 'no-store'
        assert call.response.headers['x-robots-tag'] == 'noindex, nofollow, noarchive'


def test_authenticated_admin_is_redirected_away_from_login(csrf_app):
    cookie = _login(csrf_app)

    with Given(
        csrf_app,
        '/admin/login',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin'
        assert call.response.headers['cache-control'] == 'no-store'
        assert call.response.headers['x-robots-tag'] == 'noindex, nofollow, noarchive'


def _form_csrf_values(html):
    parser = CsrfInputParser()
    parser.feed(html)
    return parser.values


def _home_form(csrf_app, csrf, action):
    with csrf_app.db.session() as session:
        record = session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        record_id = record.id
        data = deepcopy(record.draft_data)
    data.update({
        'csrf': csrf,
        'action': action,
        'record_id': record_id,
        'visible': 'yes',
        'display_order': '0',
        'hero_description': f'Changed by a valid {action} request.',
    })
    return record_id, data


def _service_form(csrf, action, **changes):
    form = {
        'csrf': csrf,
        'action': action,
        'slug': 'coverage-service',
        'title': 'Coverage service',
        'subtitle': 'A representative service',
        'description': 'A service created through the authenticated editor.',
        'icon': 'compass',
    }
    form.update(changes)
    return form


def _post_service(csrf_app, cookie, form):
    return Given(
        csrf_app,
        '/admin/services',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    )


@pytest.mark.parametrize('action', ('save_draft', 'publish'))
def test_authenticated_draft_and_publish_requests_accept_session_csrf(
    csrf_app,
    action,
):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/home',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        values = _form_csrf_values(call.response.text)
        assert values and values[0]
        assert all(value == values[0] for value in values)
        csrf = values[0]

    record_id, form = _home_form(csrf_app, csrf, action)
    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        status_key = 'published' if action == 'publish' else 'saved'
        assert call.response.status == 303
        assert call.response.headers['location'] == f'/admin/home?status={status_key}'

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert record.draft_data['hero_description'] == form['hero_description']
        if action == 'publish':
            assert record.published_data['hero_description'] == form['hero_description']
        else:
            assert record.published_data['hero_description'] != form['hero_description']


@pytest.mark.parametrize('csrf', (None, 'not-the-session-token'))
def test_editor_rejects_missing_or_invalid_csrf(csrf_app, csrf):
    cookie = _login(csrf_app)
    form = {'action': 'publish'}
    if csrf is not None:
        form['csrf'] = csrf

    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 403


def test_freshly_loaded_editor_form_submits_after_login(csrf_app):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/home',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf_values = _form_csrf_values(call.response.text)
        assert csrf_values and csrf_values[0]

    record_id, form = _home_form(csrf_app, csrf_values[0], 'save_draft')
    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/home?status=saved'

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert record.draft_data['hero_description'] == form['hero_description']


def test_dashboard_summaries_and_logout_revoke_current_session(
    csrf_app,
    monkeypatch,
):
    cookie = _login(csrf_app)
    revoked_sessions = set()
    monkeypatch.setattr(
        csrf_app.auth, 'blacklist_add', revoked_sessions.add,
    )
    monkeypatch.setattr(
        csrf_app.auth, 'blacklist_has', lambda session_id: session_id in revoked_sessions,
    )

    with csrf_app.db.session() as session:
        with session.begin():
            home = session.scalar(
                select(CMSRecord).where(CMSRecord.kind == 'home')
            )
            home.draft_data = {
                **home.draft_data,
                'hero_description': 'Dashboard draft that is not published.',
            }

    with Given(
        csrf_app,
        '/admin',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        assert 'Homepage' in call.response.text
        assert '1 item · 1 published · 1 draft' in call.response.text
        assert 'Services' in call.response.text
        assert '4 items · 4 published · 0 drafts' in call.response.text
        csrf_values = _form_csrf_values(call.response.text)
        assert len(csrf_values) == 1 and csrf_values[0]

    with Given(
        csrf_app,
        '/admin/logout',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf_values[0]},
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/login'
        assert revoked_sessions
        deleted_cookie = call.response.cookies['yhttp-accesstoken'].split(';', 1)[0]
        assert deleted_cookie.strip('"') == ''

    with Given(
        csrf_app,
        '/admin',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 403
        assert 'Content overview' not in call.response.text


@pytest.mark.parametrize(
    ('status', 'notice'),
    (
        ('uploaded', 'File uploaded to the media library.'),
        ('updated', 'Media details updated.'),
        ('deleted', 'Unused media asset deleted.'),
        ('unknown', None),
    ),
)
def test_media_library_status_shows_only_known_action_notice(
    csrf_app,
    status,
    notice,
):
    cookie = _login(csrf_app)

    with Given(
        csrf_app,
        f'/admin/media?status={status}',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        if notice:
            assert notice in call.response.text
        else:
            assert 'Unused media asset deleted.' not in call.response.text
            assert 'No media has been uploaded yet.' in call.response.text


def test_media_library_rejects_a_non_numeric_page(csrf_app):
    cookie = _login(csrf_app)

    with Given(
        csrf_app,
        '/admin/media?page=invalid',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 400
        assert 'Invalid media page.' in call.response.text


def test_image_picker_rejects_a_non_numeric_page(csrf_app):
    cookie = _login(csrf_app)

    with Given(
        csrf_app,
        '/admin/media/library?page=invalid',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 400
        assert 'Invalid media page.' in call.response.text


def test_media_library_search_returns_only_matching_filenames(csrf_app):
    cookie = _login(csrf_app)
    matching_id = str(uuid4())
    other_id = str(uuid4())
    with csrf_app.db.session() as session:
        with session.begin():
            session.add_all((
                MediaAsset(
                    id=matching_id,
                    storage_key=matching_id,
                    original_filename='Autumn-Campaign.pdf',
                    mime_type='application/pdf',
                    file_size=100,
                    alt_text='',
                    decorative=False,
                ),
                MediaAsset(
                    id=other_id,
                    storage_key=other_id,
                    original_filename='Summer-Guide.pdf',
                    mime_type='application/pdf',
                    file_size=200,
                    alt_text='',
                    decorative=False,
                ),
            ))

    with Given(
        csrf_app,
        '/admin/media?search=AUTUMN',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        assert 'Autumn-Campaign.pdf' in call.response.text
        assert 'Summer-Guide.pdf' not in call.response.text
        assert '1 result · 24 items per page' in call.response.text


def test_media_upload_rejections_return_specific_errors_without_writes(
    csrf_app,
    monkeypatch,
    tmp_path,
):
    storage = MediaStorage('local', tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/media',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    with Given(
        csrf_app,
        '/admin/media',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'action': 'upload'},
    ) as call:
        assert call.response.status == 200
        assert 'Choose an image to upload.' in call.response.text

    invalid_file = BytesIO(b'not an accepted media format')
    invalid_file.name = 'unsupported.txt'
    with Given(
        csrf_app,
        '/admin/media',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        multipart={
            'csrf': csrf,
            'action': 'upload',
            'upload': invalid_file,
        },
    ) as call:
        assert call.response.status == 200
        assert 'Allowed files: JPG, PNG, WEBP, PDF, DOCX, XLSX, and CSV.' in (
            call.response.text
        )

    with Given(
        csrf_app,
        '/admin/media',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'action': 'not-upload'},
    ) as call:
        assert call.response.status == 400
        assert 'Choose a valid media action.' in call.response.text

    pdf = BytesIO(b'%PDF-1.4\nsynthetic PDF')
    pdf.name = 'picker-document.pdf'
    with Given(
        csrf_app,
        '/admin/media?picker=1',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        multipart={
            'csrf': csrf,
            'action': 'upload',
            'upload': pdf,
        },
    ) as call:
        assert call.response.status == 400
        assert call.response.json == {
            'error': 'Choose a JPG, PNG, or WEBP image.',
        }

    with csrf_app.db.session() as session:
        assert session.scalars(select(MediaAsset)).all() == []
    assert not storage.directory.exists()


def test_media_library_upload_redirects_after_persisting_file(
    csrf_app,
    monkeypatch,
    tmp_path,
):
    storage = MediaStorage('local', tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/media',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    file_bytes = b'%PDF-1.4\nprivate test upload'
    upload = BytesIO(file_bytes)
    upload.name = 'library-upload.pdf'
    with Given(
        csrf_app,
        '/admin/media',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        multipart={
            'csrf': csrf,
            'action': 'upload',
            'default_alt': '  Not used for a document  ',
            'upload': upload,
        },
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/media?status=uploaded'

    with csrf_app.db.session() as session:
        asset = session.scalar(
            select(MediaAsset).where(
                MediaAsset.original_filename == 'library-upload.pdf',
            )
        )
        assert asset is not None
        assert asset.mime_type == 'application/pdf'
        assert storage.get(asset.storage_key) == file_bytes


def test_media_update_and_delete_missing_confirmation_and_cleanup_failure(
    csrf_app,
    monkeypatch,
    tmp_path,
):
    storage = MediaStorage('local', tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    keep_id = 'b7428a95-d4d7-4ed5-a7e9-c85a26d34931'
    cleanup_id = 'bc3d2e96-63ef-44ae-9591-12bfc1d9c325'
    file_bytes = b'synthetic lifecycle file'
    storage.put(keep_id, file_bytes, 'application/pdf')
    storage.put(cleanup_id, file_bytes, 'application/pdf')
    with csrf_app.db.session() as session:
        with session.begin():
            session.add_all((
                MediaAsset(
                    id=keep_id,
                    storage_key=keep_id,
                    original_filename='keep.pdf',
                    mime_type='application/pdf',
                    file_size=len(file_bytes),
                    alt_text='',
                    decorative=False,
                ),
                MediaAsset(
                    id=cleanup_id,
                    storage_key=cleanup_id,
                    original_filename='cleanup-fails.pdf',
                    mime_type='application/pdf',
                    file_size=len(file_bytes),
                    alt_text='',
                    decorative=False,
                ),
            ))

    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/media',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    with Given(
        csrf_app,
        f'/admin/media/{uuid4()}',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'alt_text': 'Missing asset'},
    ) as call:
        assert call.response.status == 404

    contexts = []
    original_context = cms_admin._media_context

    def capture_context(*args, **kwargs):
        context = original_context(*args, **kwargs)
        contexts.append(context)
        return context

    monkeypatch.setattr(cms_admin, '_media_context', capture_context)
    with Given(
        csrf_app,
        f'/admin/media/{keep_id}/delete',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'confirm_delete': 'no'},
    ) as call:
        assert call.response.status == 200
        assert contexts[-1]['error'] == 'Confirm deletion before removing the asset.'
    with csrf_app.db.session() as session:
        assert session.get(MediaAsset, keep_id) is not None
    assert storage.get(keep_id) == file_bytes

    missing_id = str(uuid4())
    with Given(
        csrf_app,
        f'/admin/media/{missing_id}/delete',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'confirm_delete': 'yes'},
    ) as call:
        assert call.response.status == 404

    def fail_delete(key):
        raise OSError('temporary storage deletion failure')

    monkeypatch.setattr(storage, 'delete', fail_delete)
    with Given(
        csrf_app,
        f'/admin/media/{cleanup_id}/delete',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'confirm_delete': 'yes'},
    ) as call:
        assert call.response.status == 200
        assert contexts[-1]['error'] == (
            'The media record was removed, but storage cleanup failed. '
            'Check the storage provider.'
        )
    with csrf_app.db.session() as session:
        assert session.get(MediaAsset, cleanup_id) is None
    assert storage.get(cleanup_id) == file_bytes


@pytest.mark.parametrize('cleanup_fails', (False, True))
def test_failed_media_write_reports_error_and_attempts_storage_cleanup(
    csrf_app,
    monkeypatch,
    tmp_path,
    cleanup_fails,
):
    class TestMediaStorage(MediaStorage):
        def __init__(self, directory):
            super().__init__('local', directory)
            self.written_keys = []

        def put(self, key, data, mime_type):
            super().put(key, data, mime_type)
            self.written_keys.append(key)

        def delete(self, key):
            if cleanup_fails:
                raise OSError('temporary storage cleanup failure')
            super().delete(key)

    storage = TestMediaStorage(tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/media',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf_values = _form_csrf_values(call.response.text)
        assert csrf_values and csrf_values[0]

    def fail_asset_flush(session, flush_context, instances):
        if any(isinstance(item, MediaAsset) for item in session.new):
            raise RuntimeError('simulated media record write failure')

    event.listen(Session, 'before_flush', fail_asset_flush)
    upload = BytesIO(b'%PDF-1.4\nsynthetic media upload')
    upload.name = 'failed-upload.pdf'
    try:
        with Given(
            csrf_app,
            '/admin/media',
            verb='POST',
            cookies={'yhttp-accesstoken': cookie},
            multipart={
                'csrf': csrf_values[0],
                'action': 'upload',
                'upload': upload,
            },
        ) as call:
            assert call.response.status == 200
            assert (
                'The upload could not be stored. Check the media storage '
                'configuration and try again.' in call.response.text
            )
    finally:
        event.remove(Session, 'before_flush', fail_asset_flush)

    assert len(storage.written_keys) == 1
    written_id = storage.written_keys[0]
    with csrf_app.db.session() as session:
        assert session.get(MediaAsset, written_id) is None
    assert (storage.directory / written_id).exists() is cleanup_fails


def test_service_create_edit_and_publish_persist_through_editor(csrf_app):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/services',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        csrf = _form_csrf_values(call.response.text)[0]

    with _post_service(
        csrf_app, cookie, _service_form(csrf, 'save_draft'),
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/services?status=saved'

    with csrf_app.db.session() as session:
        record = session.scalar(
            select(CMSRecord).where(
                CMSRecord.kind == 'service',
                CMSRecord.slug == 'coverage-service',
            )
        )
        assert record is not None
        record_id = record.id
        assert record.draft_data['title'] == 'Coverage service'
        assert record.published_data is None
        assert record.draft_visible is True

    with _post_service(
        csrf_app,
        cookie,
        _service_form(
            csrf,
            'publish',
            record_id=record_id,
            visible='yes',
            display_order='7',
            title='Published coverage service',
        ),
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/services?status=published'

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert record.draft_data['title'] == 'Published coverage service'
        assert record.published_data['title'] == 'Published coverage service'
        assert record.draft_visible is True
        assert record.published_visible is True
        assert record.display_order == 7


def test_rejected_duplicate_service_slug_leaves_saved_record_unchanged(csrf_app):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/services',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    form = _service_form(
        csrf,
        'save_draft',
        slug='direction',
    )
    with _post_service(csrf_app, cookie, form) as call:
        assert call.response.status == 200
        assert 'That URL slug is already in use.' in call.response.text

    with csrf_app.db.session() as session:
        existing = session.scalar(
            select(CMSRecord).where(
                CMSRecord.kind == 'service',
                CMSRecord.slug == 'direction',
            )
        )
        assert existing is not None
        assert existing.draft_data['title'] == 'Direction'
        assert existing.published_data['title'] == 'Direction'
        assert session.scalar(
            select(CMSRecord.id).where(
                CMSRecord.kind == 'service',
                CMSRecord.slug == 'coverage-service',
            )
        ) is None


def test_rejected_portfolio_create_preserves_submitted_media_and_checkbox_values(
    csrf_app,
):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/portfolio',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    now = datetime.now(timezone.utc)
    cover_id = str(uuid4())
    additional_id = str(uuid4())
    other_image_ids = [str(uuid4()) for _ in range(23)]
    with csrf_app.db.session() as session:
        with session.begin():
            existing = session.scalar(
                select(CMSRecord).where(CMSRecord.kind == 'portfolio')
            )
            duplicate_slug = existing.slug
            original_record_id = existing.id
            original_draft = deepcopy(existing.draft_data)
            original_published = deepcopy(existing.published_data)
            session.add(MediaAsset(
                id=cover_id,
                storage_key=cover_id,
                original_filename='older-selected-cover.png',
                mime_type='image/png',
                file_size=512,
                width=320,
                height=200,
                alt_text='Older cover',
                decorative=False,
                created_at=now - timedelta(days=1),
            ))
            for index, asset_id in enumerate([additional_id, *other_image_ids]):
                session.add(MediaAsset(
                    id=asset_id,
                    storage_key=asset_id,
                    original_filename=f'library-image-{index:02}.png',
                    mime_type='image/png',
                    file_size=512,
                    width=320,
                    height=200,
                    alt_text='',
                    decorative=False,
                    created_at=now + timedelta(seconds=index),
                ))

    form = {
        'csrf': csrf,
        'action': 'save_draft',
        'slug': duplicate_slug,
        'title': 'Rejected new portfolio item',
        'description': 'Submitted details should remain in the create form.',
        'category': 'Brand identity',
        'project_type': 'concept',
        'cover_asset_id': cover_id,
        'cover_alt': 'Submitted cover alt text',
        'additional_asset_ids': additional_id,
        'featured': 'yes',
    }
    with Given(
        csrf_app,
        '/admin/portfolio',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 200
        assert 'That URL slug is already in use.' in call.response.text
        assert 'data-current-filename="older-selected-cover.png"' in call.response.text
        assert f'data-current-preview="/admin/media/{cover_id}/preview"' in call.response.text
        assert f'name="cover_asset_id" value="{cover_id}"' in call.response.text
        assert (
            f'name="additional_asset_ids" value="{additional_id}" checked'
            in call.response.text
        )
        assert 'id="create-featured" name="featured" value="yes" checked' in (
            call.response.text
        )

    with csrf_app.db.session() as session:
        existing = session.get(CMSRecord, original_record_id)
        assert existing.slug == duplicate_slug
        assert existing.draft_data == original_draft
        assert existing.published_data == original_published
        assert session.scalar(
            select(CMSRecord.id).where(
                CMSRecord.kind == 'portfolio',
                CMSRecord.slug == 'rejected-new-portfolio-item',
            )
        ) is None


def test_existing_portfolio_keeps_saved_and_submitted_images_after_rejection(
    csrf_app,
):
    cookie = _login(csrf_app)
    now = datetime.now(timezone.utc)
    cover_id = str(uuid4())
    additional_id = str(uuid4())
    other_image_ids = [str(uuid4()) for _ in range(23)]
    uppercase_image_id = str(uuid4())

    with csrf_app.db.session() as session:
        with session.begin():
            records = session.scalars(
                select(CMSRecord)
                .where(CMSRecord.kind == 'portfolio')
                .order_by(CMSRecord.display_order, CMSRecord.created_at)
            ).all()
            record, duplicate = records[:2]
            record_id = record.id
            duplicate_slug = duplicate.slug
            original_slug = record.slug
            original_draft = deepcopy(record.draft_data)
            original_published = deepcopy(record.published_data)
            record.draft_data = {**record.draft_data, 'cover_asset_id': cover_id}
            original_draft = deepcopy(record.draft_data)
            for index, asset_id in enumerate([additional_id, *other_image_ids]):
                session.add(MediaAsset(
                    id=asset_id,
                    storage_key=asset_id,
                    original_filename=f'portfolio-image-{index:02}.png',
                    mime_type='image/png',
                    file_size=512,
                    width=320,
                    height=200,
                    alt_text='',
                    decorative=False,
                    created_at=now + timedelta(seconds=index),
                ))
            session.add(MediaAsset(
                id=cover_id,
                storage_key=cover_id,
                original_filename='older-saved-cover.png',
                mime_type='image/png',
                file_size=512,
                width=320,
                height=200,
                alt_text='Saved cover',
                decorative=False,
                created_at=now - timedelta(days=1),
            ))
            session.add(MediaAsset(
                id=uppercase_image_id,
                storage_key=uppercase_image_id,
                original_filename='uppercase-image-mime.png',
                mime_type='IMAGE/PNG',
                file_size=512,
                width=320,
                height=200,
                alt_text='',
                decorative=False,
                created_at=now + timedelta(days=1),
            ))

    with Given(
        csrf_app,
        '/admin/portfolio',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]
        assert 'data-current-filename="older-saved-cover.png"' in call.response.text
        assert f'data-current-preview="/admin/media/{cover_id}/preview"' in call.response.text
        assert 'uppercase-image-mime.png' not in call.response.text

    form = {
        name: original_draft[name]
        for name, _, _, _ in FIELD_DEFINITIONS['portfolio']
        if name in original_draft and name != 'additional_asset_ids'
    }
    form.update({
        'csrf': csrf,
        'action': 'save_draft',
        'record_id': record_id,
        'slug': duplicate_slug,
        'title': 'Rejected edited portfolio',
        'cover_asset_id': cover_id,
        'additional_asset_ids': additional_id,
        'featured': 'yes',
    })
    with Given(
        csrf_app,
        '/admin/portfolio',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 200
        assert 'That URL slug is already in use.' in call.response.text
        assert 'data-current-filename="older-saved-cover.png"' in call.response.text
        assert (
            f'name="additional_asset_ids" value="{additional_id}" checked'
            in call.response.text
        )
        assert f'name="featured" value="yes" checked' in call.response.text

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert record.slug == original_slug
        assert record.draft_data == original_draft
        assert record.published_data == original_published


def test_editor_rejections_report_specific_errors_without_changing_records(
    csrf_app,
):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/services',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    with csrf_app.db.session() as session:
        service = session.scalar(
            select(CMSRecord).where(
                CMSRecord.kind == 'service', CMSRecord.slug == 'direction',
            )
        )
        portfolio = session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'portfolio')
        )
        service_id = service.id
        portfolio_id = portfolio.id
        service_before = (
            service.slug, deepcopy(service.draft_data),
            deepcopy(service.published_data), service.display_order,
            service.archived,
        )
        portfolio_before = (
            portfolio.slug, deepcopy(portfolio.draft_data),
            deepcopy(portfolio.published_data), portfolio.display_order,
            portfolio.archived,
        )

    with Given(
        csrf_app,
        '/admin/services',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'action': 'not-an-editor-action'},
    ) as call:
        assert call.response.status == 400
        assert 'Choose a valid content action.' in call.response.text

    with Given(
        csrf_app,
        '/admin/services',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'action': 'archive'},
    ) as call:
        assert call.response.status == 200
        assert 'Save this item before using that action.' in call.response.text

    with Given(
        csrf_app,
        '/admin/services',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={
            'csrf': csrf,
            'action': 'save_draft',
            'record_id': portfolio_id,
        },
    ) as call:
        assert call.response.status == 200
        assert 'Content item not found.' in call.response.text

    with csrf_app.db.session() as session:
        service = session.get(CMSRecord, service_id)
        portfolio = session.get(CMSRecord, portfolio_id)
        assert (
            service.slug, service.draft_data, service.published_data,
            service.display_order, service.archived,
        ) == service_before
        assert (
            portfolio.slug, portfolio.draft_data, portfolio.published_data,
            portfolio.display_order, portfolio.archived,
        ) == portfolio_before


def test_home_editor_updates_singleton_when_record_id_is_missing(csrf_app):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/home',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    record_id, form = _home_form(csrf_app, csrf, 'save_draft')
    form.pop('record_id')
    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/home?status=saved'

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert record.slug == 'homepage'
        assert record.draft_data['hero_description'] == form['hero_description']


@pytest.mark.parametrize(
    ('display_order', 'error'),
    (
        ('not-a-number', 'Display order must be a whole number.'),
        ('100001', 'Display order must be between -100000 and 100000.'),
    ),
)
def test_invalid_service_order_rejection_preserves_record(
    csrf_app,
    display_order,
    error,
):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/services',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    with csrf_app.db.session() as session:
        record = session.scalar(
            select(CMSRecord).where(
                CMSRecord.kind == 'service', CMSRecord.slug == 'direction',
            )
        )
        record_id = record.id
        before = (
            record.slug, deepcopy(record.draft_data),
            deepcopy(record.published_data), record.display_order,
            record.draft_visible,
        )

    form = _service_form(
        csrf, 'save_draft', record_id=record_id, slug='direction',
        title='Must not be saved', display_order=display_order, visible='yes',
    )
    with _post_service(csrf_app, cookie, form) as call:
        assert call.response.status == 200
        assert error in call.response.text

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert (
            record.slug, record.draft_data, record.published_data,
            record.display_order, record.draft_visible,
        ) == before


def test_service_reorder_archive_restore_and_unpublish_lifecycle(csrf_app):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/services',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    with csrf_app.db.session() as session:
        record = session.scalar(
            select(CMSRecord).where(
                CMSRecord.kind == 'service',
                CMSRecord.slug == 'creation',
            )
        )
        direction = session.scalar(
            select(CMSRecord).where(
                CMSRecord.kind == 'service',
                CMSRecord.slug == 'direction',
            )
        )
        record_id = record.id
        assert direction.display_order < record.display_order

    for action, status_key in (
        ('move_up', 'ordered'),
        ('move_down', 'ordered'),
        ('archive', 'archived'),
        ('restore', 'restored'),
        ('unpublish', 'unpublished'),
    ):
        with _post_service(
            csrf_app,
            cookie,
            {'csrf': csrf, 'action': action, 'record_id': record_id},
        ) as call:
            assert call.response.status == 303
            assert call.response.headers['location'] == f'/admin/services?status={status_key}'

        with csrf_app.db.session() as session:
            record = session.get(CMSRecord, record_id)
            direction = session.scalar(
                select(CMSRecord).where(
                    CMSRecord.kind == 'service',
                    CMSRecord.slug == 'direction',
                )
            )
            if action == 'move_up':
                assert record.display_order < direction.display_order
            elif action == 'move_down':
                assert record.display_order > direction.display_order
            elif action == 'archive':
                assert record.archived is True
                archived_order = record.display_order
            elif action == 'restore':
                assert record.archived is False
            else:
                assert record.published_data is None
                assert record.published_at is None
                assert record.published_visible is False
        if action == 'archive':
            with _post_service(
                csrf_app,
                cookie,
                {'csrf': csrf, 'action': 'move_up', 'record_id': record_id},
            ) as call:
                assert call.response.status == 200
                assert 'Item not found.' in call.response.text
            with csrf_app.db.session() as session:
                record = session.get(CMSRecord, record_id)
                assert record.archived is True
                assert record.display_order == archived_order


def test_rejected_resource_edit_keeps_out_of_page_media_selections(
    csrf_app,
):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        '/admin/resources',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf_values = _form_csrf_values(call.response.text)
        assert csrf_values
        csrf = csrf_values[0]

    now = datetime.now(timezone.utc)
    image_ids = [str(uuid4()) for _ in range(25)]
    file_ids = [str(uuid4()) for _ in range(25)]
    with csrf_app.db.session() as session:
        with session.begin():
            record = session.scalar(
                select(CMSRecord)
                .where(CMSRecord.kind == 'resource')
                .order_by(CMSRecord.display_order, CMSRecord.created_at)
            )
            record_id = record.id
            original_draft = deepcopy(record.draft_data)
            original_published = deepcopy(record.published_data)
            original_slug = record.slug
            for index, asset_id in enumerate(image_ids):
                session.add(MediaAsset(
                    id=asset_id,
                    storage_key=asset_id,
                    original_filename=(
                        'selected-cover.png' if index == 0 else
                        f'library-cover-{index:02}.png'
                    ),
                    mime_type='image/png',
                    file_size=2048,
                    width=640,
                    height=400,
                    alt_text='Synthetic test cover',
                    decorative=False,
                    created_at=now + timedelta(days=index),
                ))
            for index, asset_id in enumerate(file_ids):
                session.add(MediaAsset(
                    id=asset_id,
                    storage_key=asset_id,
                    original_filename=(
                        'selected-guide.pdf' if index == 0 else
                        f'library-guide-{index:02}.pdf'
                    ),
                    mime_type='application/pdf',
                    file_size=4096,
                    alt_text='',
                    decorative=False,
                    created_at=now + timedelta(days=index),
                ))

    with csrf_app.db.session() as session:
        recent_images = session.scalars(
            select(MediaAsset.id)
            .where(MediaAsset.mime_type.startswith('image/'))
            .order_by(MediaAsset.created_at.desc())
            .limit(24)
        ).all()
        recent_files = session.scalars(
            select(MediaAsset.id)
            .where(~MediaAsset.mime_type.startswith('image/'))
            .order_by(MediaAsset.created_at.desc())
            .limit(24)
        ).all()
        assert image_ids[0] not in recent_images
        assert file_ids[0] not in recent_files

    form = {
        name: original_draft[name]
        for name, _, _, _ in FIELD_DEFINITIONS['resource']
        if name in original_draft
    }
    form.update({
        'csrf': csrf,
        'action': 'save_draft',
        'record_id': record_id,
        'visible': 'yes',
        'display_order': '0',
        'title': 'Submitted title retained after validation',
        'format': 'XLSX',
        'availability': 'coming_soon',
        'cover_asset_id': image_ids[0],
        'file_asset_id': file_ids[0],
    })
    with Given(
        csrf_app,
        '/admin/resources',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 200
        assert 'The selected file format does not match the resource format.' in (
            call.response.text
        )
        assert 'value="Submitted title retained after validation"' in call.response.text
        assert f'name="cover_asset_id" value="{image_ids[0]}"' in call.response.text
        assert f'data-current-filename="selected-cover.png"' in call.response.text
        assert f'data-current-preview="/admin/media/{image_ids[0]}/preview"' in (
            call.response.text
        )
        assert f'<option value="{file_ids[0]}" selected>' in call.response.text
        assert 'aria-invalid="true"' in call.response.text

    with csrf_app.db.session() as session:
        record = session.get(CMSRecord, record_id)
        assert record.slug == original_slug
        assert record.draft_data == original_draft
        assert record.published_data == original_published


def test_media_metadata_reference_removal_and_asset_deletion(
    csrf_app,
    monkeypatch,
    tmp_path,
):
    storage = MediaStorage('local', tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    cookie = _login(csrf_app)
    asset_id = '7a93b7c2-e8c1-4cc6-b427-a83696c399e0'
    asset_bytes = b'synthetic test image bytes'
    storage.put(asset_id, asset_bytes, 'image/png')
    asset_path = storage.directory / asset_id

    with csrf_app.db.session() as session:
        with session.begin():
            seed_records(session)
            portfolio = session.scalar(
                select(CMSRecord).where(CMSRecord.kind == 'portfolio')
            )
            portfolio_id = portfolio.id
            portfolio_form = {
                name: portfolio.draft_data[name]
                for name, _, _, _ in FIELD_DEFINITIONS['portfolio']
                if name in portfolio.draft_data and name != 'additional_asset_ids'
            }
            session.add(MediaAsset(
                id=asset_id,
                storage_key=asset_id,
                original_filename='temporary-cover.png',
                mime_type='image/png',
                file_size=len(asset_bytes),
                width=2,
                height=2,
                alt_text='Original alt text',
                decorative=False,
            ))

    with Given(
        csrf_app,
        '/admin/services',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        csrf = _form_csrf_values(call.response.text)[0]

    with Given(
        csrf_app,
        f'/admin/media/{asset_id}',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={
            'csrf': csrf,
            'alt_text': '  Temporary portfolio cover  ',
            'decorative': '',
        },
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/media?status=updated'
    with csrf_app.db.session() as session:
        asset = session.get(MediaAsset, asset_id)
        assert asset.alt_text == 'Temporary portfolio cover'
        assert asset.decorative is False

    with Given(
        csrf_app,
        f'/admin/media/{asset_id}',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={
            'csrf': csrf,
            'alt_text': 'Decorative media should not keep alt text',
            'decorative': 'yes',
        },
    ) as call:
        assert call.response.status == 303
    with csrf_app.db.session() as session:
        asset = session.get(MediaAsset, asset_id)
        assert asset.decorative is True
        assert asset.alt_text == ''

    portfolio_form.update({
        'csrf': csrf,
        'action': 'save_draft',
        'record_id': portfolio_id,
        'visible': 'yes',
        'display_order': '0',
        'cover_asset_id': asset_id,
        'cover_alt': 'Portfolio cover',
    })
    with Given(
        csrf_app,
        '/admin/portfolio',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=portfolio_form,
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/portfolio?status=saved'

    refusal_contexts = []
    original_media_context = cms_admin._media_context

    def capture_media_context(*args, **kwargs):
        context = original_media_context(*args, **kwargs)
        refusal_contexts.append(context)
        return context

    monkeypatch.setattr(cms_admin, '_media_context', capture_media_context)
    with Given(
        csrf_app,
        f'/admin/media/{asset_id}/delete',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'confirm_delete': 'yes'},
    ) as call:
        assert call.response.status == 200
        assert refusal_contexts[-1]['error'] == (
            'This asset is still used by a draft or published item.'
        )
    with csrf_app.db.session() as session:
        asset = session.get(MediaAsset, asset_id)
        portfolio = session.get(CMSRecord, portfolio_id)
        assert asset is not None
        assert portfolio.draft_data['cover_asset_id'] == asset_id
    assert asset_path.read_bytes() == asset_bytes

    portfolio_form.update(action='save_draft', cover_asset_id='')
    with Given(
        csrf_app,
        '/admin/portfolio',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=portfolio_form,
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/portfolio?status=saved'
    with csrf_app.db.session() as session:
        asset = session.get(MediaAsset, asset_id)
        portfolio = session.get(CMSRecord, portfolio_id)
        assert portfolio.draft_data['cover_asset_id'] == ''
        assert asset is not None
    assert asset_path.read_bytes() == asset_bytes

    with Given(
        csrf_app,
        f'/admin/media/{asset_id}/delete',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form={'csrf': csrf, 'confirm_delete': 'yes'},
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/media?status=deleted'
    with csrf_app.db.session() as session:
        assert session.get(MediaAsset, asset_id) is None
    assert not asset_path.exists()


def test_admin_media_preview_and_download_stream_storage_bytes_and_headers(
    csrf_app,
    monkeypatch,
    tmp_path,
):
    storage = MediaStorage('local', tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    image_id = 'ca0b85ce-1a46-4b79-957b-b1ec452caaf1'
    document_id = '80bb2ea0-b4ed-47bf-819e-01c58a1ba5d0'
    image_bytes = b'synthetic preview image'
    document_bytes = b'synthetic private download'
    storage.put(image_id, image_bytes, 'image/png')
    storage.put(document_id, document_bytes, 'application/pdf')
    with csrf_app.db.session() as session:
        with session.begin():
            session.add_all((
                MediaAsset(
                    id=image_id,
                    storage_key=image_id,
                    original_filename='preview.png',
                    mime_type='image/png',
                    file_size=len(image_bytes),
                    alt_text='Preview image',
                    decorative=False,
                ),
                MediaAsset(
                    id=document_id,
                    storage_key=document_id,
                    original_filename='Studio Field Guide.pdf',
                    mime_type='application/pdf',
                    file_size=len(document_bytes),
                    alt_text='',
                    decorative=False,
                ),
            ))

    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        f'/admin/media/{image_id}/preview',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        assert call.response.body == image_bytes
        assert call.response.headers['content-type'] == 'image/png'
        assert call.response.headers['content-length'] == str(len(image_bytes))
        assert call.response.headers['cache-control'] == 'private, no-store'
        assert call.response.headers['x-content-type-options'] == 'nosniff'

    with Given(
        csrf_app,
        f'/admin/media/{document_id}/preview',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 403

    with Given(
        csrf_app,
        f'/admin/media/{document_id}/download',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        assert call.response.body == document_bytes
        assert call.response.headers['content-type'] == 'application/pdf'
        assert call.response.headers['content-length'] == str(len(document_bytes))
        assert call.response.headers['cache-control'] == 'private, no-store'
        assert call.response.headers['x-content-type-options'] == 'nosniff'
        assert call.response.headers['content-disposition'] == (
            "attachment; filename*=UTF-8''Studio%20Field%20Guide.pdf"
        )


def test_admin_and_public_media_routes_reject_missing_or_wrong_kind_assets(
    csrf_app,
):
    cookie = _login(csrf_app)
    missing_id = str(uuid4())
    document_id = str(uuid4())
    with csrf_app.db.session() as session:
        with session.begin():
            session.add(MediaAsset(
                id=document_id,
                storage_key=document_id,
                original_filename='private-guide.pdf',
                mime_type='application/pdf',
                file_size=100,
                alt_text='',
                decorative=False,
            ))

    for action in ('preview', 'download'):
        with Given(
            csrf_app,
            f'/admin/media/{missing_id}/{action}',
            cookies={'yhttp-accesstoken': cookie},
        ) as call:
            assert call.response.status == 404

    with Given(csrf_app, f'/media/{missing_id}') as call:
        assert call.response.status == 404

    with Given(csrf_app, f'/media/{document_id}') as call:
        assert call.response.status == 404


def test_resource_download_handles_unavailable_external_and_invalid_file_assets(
    csrf_app,
):
    image_id = str(uuid4())
    missing_file_id = str(uuid4())
    resource_data = {
        'not-ready': {
            'availability': 'coming_soon',
            'file_asset_id': '',
            'external_url': '',
        },
        'external-resource': {
            'availability': 'available',
            'file_asset_id': '',
            'external_url': 'https://downloads.example.test/guide',
        },
        'missing-file': {
            'availability': 'available',
            'file_asset_id': missing_file_id,
            'external_url': '',
        },
        'image-as-file': {
            'availability': 'available',
            'file_asset_id': image_id,
            'external_url': '',
        },
    }
    with csrf_app.db.session() as session:
        with session.begin():
            session.add(MediaAsset(
                id=image_id,
                storage_key=image_id,
                original_filename='image-is-not-a-download.png',
                mime_type='image/png',
                file_size=100,
                width=10,
                height=10,
                alt_text='',
                decorative=False,
            ))
            for slug, data in resource_data.items():
                session.add(CMSRecord(
                    kind='resource',
                    slug=slug,
                    draft_data=data,
                    published_data=data,
                    display_order=0,
                    draft_visible=True,
                    published_visible=True,
                    archived=False,
                ))

    with Given(csrf_app, '/resources/not-ready/download') as call:
        assert call.response.status == 404

    with Given(csrf_app, '/resources/external-resource/download') as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == (
            'https://downloads.example.test/guide'
        )

    with Given(csrf_app, '/resources/missing-file/download') as call:
        assert call.response.status == 404

    with Given(csrf_app, '/resources/image-as-file/download') as call:
        assert call.response.status == 404


def test_public_media_and_resource_download_responses(
    csrf_app,
    monkeypatch,
    tmp_path,
):
    storage = MediaStorage('local', tmp_path / 'media')
    monkeypatch.setattr(csrf_app, 'cms_storage', storage)
    image_id = '07d7647a-a8ef-4a4b-95da-9027146be652'
    document_id = '7c3e394c-0826-4910-9a26-ff2052717c9e'
    missing_file_id = 'ff45b697-5f87-4e57-984a-0e03f4f8c6db'
    image_bytes = b'published public image'
    document_bytes = b'published resource download'
    storage.put(image_id, image_bytes, 'image/webp')
    storage.put(document_id, document_bytes, 'application/pdf')

    with csrf_app.db.session() as session:
        with session.begin():
            session.add_all((
                MediaAsset(
                    id=image_id,
                    storage_key=image_id,
                    original_filename='public-cover.webp',
                    mime_type='image/webp',
                    file_size=len(image_bytes),
                    alt_text='Published cover',
                    decorative=False,
                ),
                MediaAsset(
                    id=document_id,
                    storage_key=document_id,
                    original_filename='Brand Workbook.pdf',
                    mime_type='application/pdf',
                    file_size=len(document_bytes),
                    alt_text='',
                    decorative=False,
                ),
                MediaAsset(
                    id=missing_file_id,
                    storage_key=missing_file_id,
                    original_filename='missing-guide.pdf',
                    mime_type='application/pdf',
                    file_size=100,
                    alt_text='',
                    decorative=False,
                ),
            ))
            home = session.scalar(
                select(CMSRecord).where(CMSRecord.kind == 'home')
            )
            home.published_data = dict(
                home.published_data,
                hero_visual_asset_id=image_id,
            )
            session.add_all((
                CMSRecord(
                    kind='resource',
                    slug='coverage-workbook',
                    draft_data={
                        'availability': 'available',
                        'external_url': '',
                        'file_asset_id': document_id,
                    },
                    published_data={
                        'availability': 'available',
                        'external_url': '',
                        'file_asset_id': document_id,
                    },
                    published_visible=True,
                    archived=False,
                ),
                CMSRecord(
                    kind='resource',
                    slug='missing-storage-file',
                    draft_data={
                        'availability': 'available',
                        'external_url': '',
                        'file_asset_id': missing_file_id,
                    },
                    published_data={
                        'availability': 'available',
                        'external_url': '',
                        'file_asset_id': missing_file_id,
                    },
                    published_visible=True,
                    archived=False,
                ),
            ))

    with Given(csrf_app, f'/media/{image_id}') as call:
        assert call.response.status == 200
        assert call.response.body == image_bytes
        assert call.response.headers['content-type'] == 'image/webp'
        assert call.response.headers['content-length'] == str(len(image_bytes))
        assert call.response.headers['cache-control'] == 'public, max-age=300'
        assert call.response.headers['x-content-type-options'] == 'nosniff'

    with Given(csrf_app, '/resources/coverage-workbook/download') as call:
        assert call.response.status == 200
        assert call.response.body == document_bytes
        assert call.response.headers['content-type'] == 'application/pdf'
        assert call.response.headers['content-length'] == str(len(document_bytes))
        assert call.response.headers['cache-control'] == 'private, no-store'
        assert call.response.headers['x-content-type-options'] == 'nosniff'
        assert call.response.headers['content-disposition'] == (
            "attachment; filename*=UTF-8''Brand%20Workbook.pdf"
        )

    with Given(csrf_app, '/resources/unknown-workbook/download') as call:
        assert call.response.status == 404

    with Given(csrf_app, '/resources/missing-storage-file/download') as call:
        assert call.response.status == 503
        assert 'Media storage is temporarily unavailable.' in call.response.text


def test_home_hero_visual_draft_publish_and_remove_through_editor(
    csrf_app,
    monkeypatch,
):
    cookie = _login(csrf_app)
    asset_id = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    with csrf_app.db.session() as session:
        with session.begin():
            session.add(MediaAsset(
                id=asset_id,
                storage_key=asset_id,
                original_filename='hero-visual.webp',
                mime_type='image/webp',
                file_size=1200,
                width=1200,
                height=800,
                alt_text='Layered paper forms opening into an expressive shape.',
                decorative=False,
            ))
    monkeypatch.setattr(
        csrf_app.cms_storage, 'get', lambda storage_key: b'webp image bytes',
    )

    with Given(
        csrf_app,
        '/admin/home',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert call.response.status == 200
        assert 'Hero visual' in call.response.text
        assert 'Choose from Media Library' in call.response.text
        assert 'Upload new image' in call.response.text
        assert 'Remove image' in call.response.text
        csrf = _form_csrf_values(call.response.text)[0]

    record_id, form = _home_form(csrf_app, csrf, 'save_draft')
    with csrf_app.db.session() as session:
        home = session.get(CMSRecord, record_id)
        form['hero_description'] = home.draft_data['hero_description']
        original_headline = home.draft_data['headline']
        original_cta = (
            home.draft_data['primary_cta_label'],
            home.draft_data['primary_cta_href'],
            home.draft_data['secondary_cta_label'],
            home.draft_data['secondary_cta_href'],
        )
    form.update(
        hero_visual_asset_id=asset_id,
        hero_visual_alt='',
        hero_visual_decorative='',
    )

    with Given(csrf_app, f'/media/{asset_id}') as call:
        assert call.response.status == 404
    with Given(csrf_app, '/') as call:
        assert f'src="/media/{asset_id}"' not in call.response.text

    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/home?status=saved'
    with Given(csrf_app, '/') as call:
        assert f'src="/media/{asset_id}"' not in call.response.text
    with Given(
        csrf_app,
        '/admin/home',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        assert f'name="hero_visual_asset_id" value="{asset_id}"' in call.response.text

    form['action'] = 'publish'
    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 303
        assert call.response.headers['location'] == '/admin/home?status=published'
    with Given(csrf_app, '/') as call:
        assert f'class="hero hero-with-visual"' in call.response.text
        assert f'src="/media/{asset_id}"' in call.response.text
        assert 'alt="Layered paper forms opening into an expressive shape."' in call.response.text
        assert 'width="1200" height="800" loading="eager"' in call.response.text
        assert 'Clear strategy.' in call.response.text
        assert 'Distinctive' in call.response.text
        assert 'Explore Our Services' in call.response.text
        assert 'Explore Free Tools' in call.response.text

    with Given(csrf_app, f'/media/{asset_id}') as call:
        assert call.response.status == 200

    form.update(
        action='save_draft',
        hero_visual_asset_id='',
        hero_visual_alt='',
        hero_visual_decorative='',
    )
    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 303
    with Given(csrf_app, '/') as call:
        assert f'src="/media/{asset_id}"' in call.response.text

    form['action'] = 'publish'
    with Given(
        csrf_app,
        '/admin/home',
        verb='POST',
        cookies={'yhttp-accesstoken': cookie},
        form=form,
    ) as call:
        assert call.response.status == 303
    with Given(csrf_app, '/') as call:
        assert f'class="hero hero-with-visual"' not in call.response.text
        assert f'src="/media/{asset_id}"' not in call.response.text
    with csrf_app.db.session() as session:
        assert session.get(MediaAsset, asset_id) is not None
        home = session.get(CMSRecord, record_id)
        assert home.published_data['headline'] == original_headline
        assert (
            home.published_data['primary_cta_label'],
            home.published_data['primary_cta_href'],
            home.published_data['secondary_cta_label'],
            home.published_data['secondary_cta_href'],
        ) == original_cta


@pytest.mark.parametrize(
    'section', ('home', 'services', 'portfolio', 'resources', 'settings'),
)
def test_each_editor_section_renders_the_authenticated_csrf_value(
    csrf_app,
    section,
):
    cookie = _login(csrf_app)
    with Given(
        csrf_app,
        f'/admin/{section}',
        cookies={'yhttp-accesstoken': cookie},
    ) as call:
        values = _form_csrf_values(call.response.text)
        assert values and values[0]
        assert all(value == values[0] for value in values)
