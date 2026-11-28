from io import BytesIO
import builtins
import struct
from types import SimpleNamespace
from types import ModuleType
import sys
import zipfile
import zlib

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from mahnil.cms.content import (
    _asset,
    _url,
    publish_record,
    public_homepage,
    record_status,
    referenced_asset_ids,
    seed_records,
    validate_content,
)
from mahnil.cms.storage import (
    MediaStorage,
    StorageConfigurationError,
)
from mahnil.cms.uploads import InvalidUpload, inspect_upload
from mahnil.common.models import BaseModel, CMSRecord, MediaAsset


class MultiValueForm(dict):
    """Small request-form adapter for fields that may be submitted repeatedly."""

    def getall(self, name):
        value = self.get(name, [])
        return value if isinstance(value, list) else [value]


def add_asset(session, asset_id, filename, mime_type):
    session.add(MediaAsset(
        id=asset_id,
        storage_key=asset_id,
        original_filename=filename,
        mime_type=mime_type,
        file_size=128,
        alt_text='A useful description',
        decorative=False,
    ))
    session.flush()


def png_with_dimensions(width, height):
    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', crc)

    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', header)
        + chunk(b'IEND', b'')
    )


@pytest.fixture
def cms_session():
    engine = create_engine('sqlite:///:memory:')
    BaseModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_seed_is_idempotent_and_keeps_admin_edits(cms_session):
    with cms_session.begin():
        assert seed_records(cms_session) == 11
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        home.draft_data = dict(home.draft_data, hero_description='Owner edit')

    with cms_session.begin():
        assert seed_records(cms_session) == 0
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        assert home.draft_data['hero_description'] == 'Owner edit'


def test_homepage_uses_published_snapshot_until_publish(cms_session):
    with cms_session.begin():
        seed_records(cms_session)
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        published_description = home.published_data['hero_description']
        home.draft_data = dict(home.draft_data, hero_description='Draft only')
        assert record_status(home) == 'Draft changes'

    assert public_homepage(cms_session)['home']['hero_description'] == published_description
    cms_session.rollback()

    with cms_session.begin():
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        publish_record(home)
        assert record_status(home) == 'Published'

    assert public_homepage(cms_session)['home']['hero_description'] == 'Draft only'


def test_legacy_agency_placeholder_renders_current_brand_without_rewriting_data(
    cms_session,
):
    with cms_session.begin():
        seed_records(cms_session)
        settings = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'settings')
        )
        settings.published_data = dict(
            settings.published_data, agency_name='[Agency Name]',
        )

    assert public_homepage(cms_session)['agency']['name'] == 'Mahnil Digital'
    cms_session.rollback()

    settings = cms_session.scalar(
        select(CMSRecord).where(CMSRecord.kind == 'settings')
    )
    assert settings.published_data['agency_name'] == '[Agency Name]'


def test_home_hero_visual_draft_publish_and_removal_preserve_media(cms_session):
    asset_id = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    with cms_session.begin():
        seed_records(cms_session)
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        cms_session.add(MediaAsset(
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
        draft = dict(home.draft_data)
        draft.update(hero_visual_asset_id=asset_id, hero_visual_alt='')
        home.draft_data = validate_content('home', draft, cms_session)

    draft_page = public_homepage(cms_session)
    assert not draft_page['home']['hero_visual_asset_id']
    assert asset_id in referenced_asset_ids(cms_session)
    assert asset_id not in referenced_asset_ids(
        cms_session, published_only=True,
    )
    cms_session.rollback()

    with cms_session.begin():
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        publish_record(home)

    published = public_homepage(cms_session)['home']
    assert published['hero_visual_asset_id'] == asset_id
    assert published['hero_visual_alt'] == (
        'Layered paper forms opening into an expressive shape.'
    )
    assert published['hero_visual_width'] == 1200
    assert published['hero_visual_height'] == 800
    cms_session.rollback()

    with cms_session.begin():
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        draft = dict(home.draft_data)
        draft['hero_visual_decorative'] = True
        home.draft_data = validate_content('home', draft, cms_session)
        publish_record(home)

    assert public_homepage(cms_session)['home']['hero_visual_alt'] == ''
    cms_session.rollback()

    with cms_session.begin():
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        draft = dict(home.draft_data)
        draft.update(
            hero_visual_asset_id='',
            hero_visual_alt='',
            hero_visual_decorative=False,
        )
        home.draft_data = validate_content('home', draft, cms_session)

    assert public_homepage(cms_session)['home']['hero_visual_asset_id'] == asset_id
    assert cms_session.get(MediaAsset, asset_id) is not None
    cms_session.rollback()

    with cms_session.begin():
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        publish_record(home)

    removed = public_homepage(cms_session)['home']
    assert not removed['hero_visual_asset_id']
    assert asset_id not in referenced_asset_ids(
        cms_session, published_only=True,
    )
    cms_session.rollback()
    assert cms_session.get(MediaAsset, asset_id) is not None


def test_unpublished_and_hidden_records_do_not_reach_public_homepage(cms_session):
    with cms_session.begin():
        seed_records(cms_session)
        service = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'service')
        )
        service.draft_data = dict(service.draft_data, title='Draft title')
        service.published_visible = False

    page = public_homepage(cms_session)
    assert len(page['services']) == 3
    assert all(service['title'] != 'Draft title' for service in page['services'])


def test_publishing_a_hidden_home_does_not_restore_hardcoded_copy(cms_session):
    with cms_session.begin():
        seed_records(cms_session)
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        home.published_visible = False

    page = public_homepage(cms_session)
    assert page['home']['hero_description'] == ''


def test_upload_validation_uses_file_contents_and_limits(cms_session):
    pdf = SimpleNamespace(filename='guide.pdf', file=BytesIO(b'%PDF-1.7\ncontent'))
    inspected = inspect_upload(pdf)
    assert inspected['mime_type'] == 'application/pdf'
    assert inspected['extension'] == '.pdf'

    executable = SimpleNamespace(filename='payload.exe', file=BytesIO(b'MZ'))
    with pytest.raises(InvalidUpload, match='Allowed files'):
        inspect_upload(executable)

    mislabeled = SimpleNamespace(filename='payload.pdf', file=BytesIO(b'MZ'))
    with pytest.raises(InvalidUpload, match='valid PDF'):
        inspect_upload(mislabeled)

    large_pdf = SimpleNamespace(
        filename='large.pdf',
        file=BytesIO(b'%PDF-' + (b'a' * (10 * 1024 * 1024))),
    )
    with pytest.raises(InvalidUpload, match='10 MB'):
        inspect_upload(large_pdf)


def test_upload_validation_rejects_empty_files_and_invalid_image_data():
    with pytest.raises(InvalidUpload, match='valid filename'):
        inspect_upload(SimpleNamespace(filename=' . ', file=BytesIO(b'ignored')))
    with pytest.raises(InvalidUpload, match='file is empty'):
        inspect_upload(SimpleNamespace(filename='empty.pdf', file=BytesIO(b'')))
    with pytest.raises(InvalidUpload, match='valid PDF'):
        inspect_upload(SimpleNamespace(filename='guide.pdf', file=BytesIO(b'not a PDF')))
    with pytest.raises(InvalidUpload, match='not a valid supported image'):
        inspect_upload(SimpleNamespace(filename='photo.png', file=BytesIO(b'not an image')))


def test_image_upload_matches_extension_and_rejects_large_images():
    from PIL import Image

    png = BytesIO()
    Image.new('RGB', (2, 3), color=(20, 40, 60)).save(png, format='PNG')
    image_bytes = png.getvalue()
    inspected = inspect_upload(
        SimpleNamespace(filename='small.png', file=BytesIO(image_bytes))
    )
    assert inspected['mime_type'] == 'image/png'
    assert inspected['width'] == 2
    assert inspected['height'] == 3
    assert inspected['data'] == image_bytes

    with pytest.raises(InvalidUpload, match='does not match its file extension'):
        inspect_upload(SimpleNamespace(filename='misnamed.jpg', file=BytesIO(image_bytes)))

    oversized_header = png_with_dimensions(5500, 5500)
    with pytest.raises(InvalidUpload, match='30 megapixels or smaller'):
        inspect_upload(
            SimpleNamespace(filename='oversized.png', file=BytesIO(oversized_header))
        )


def test_image_upload_reports_unavailable_image_validation(monkeypatch):
    original_import = builtins.__import__

    def import_without_pillow(name, *args, **kwargs):
        if name == 'PIL' or name.startswith('PIL.'):
            raise ImportError('Pillow unavailable in test environment')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', import_without_pillow)
    field = SimpleNamespace(filename='photo.png', file=BytesIO(b'png payload'))
    with pytest.raises(InvalidUpload, match='Image validation is unavailable'):
        inspect_upload(field)


def test_office_uploads_validate_required_archive_members_and_corrupt_zips():
    office_documents = (
        ('.docx', 'word/document.xml',
         'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
        ('.xlsx', 'xl/workbook.xml',
         'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
    )
    for extension, required_member, mime_type in office_documents:
        document = BytesIO()
        with zipfile.ZipFile(document, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
            archive.writestr(required_member, '<document/>')
        inspected = inspect_upload(SimpleNamespace(
            filename=f'valid{extension}', file=BytesIO(document.getvalue()),
        ))
        assert inspected['mime_type'] == mime_type
        assert inspected['extension'] == extension

        missing_member = BytesIO()
        with zipfile.ZipFile(missing_member, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
        with pytest.raises(InvalidUpload, match='invalid contents'):
            inspect_upload(SimpleNamespace(
                filename=f'missing{extension}', file=BytesIO(missing_member.getvalue()),
            ))

        with pytest.raises(InvalidUpload, match='valid Office document'):
            inspect_upload(SimpleNamespace(
                filename=f'corrupt{extension}', file=BytesIO(b'not a zip archive'),
            ))


def test_csv_upload_requires_utf8_text_and_rejects_nul_bytes():
    csv_bytes = b'\xef\xbb\xbfname,city\nA,Muscat\n'
    inspected = inspect_upload(
        SimpleNamespace(filename='contacts.csv', file=BytesIO(csv_bytes))
    )
    assert inspected['mime_type'] == 'text/csv'
    assert inspected['extension'] == '.csv'
    assert inspected['data'] == csv_bytes

    with pytest.raises(InvalidUpload, match='UTF-8 text encoding'):
        inspect_upload(SimpleNamespace(filename='bad-encoding.csv', file=BytesIO(b'\xff')))
    with pytest.raises(InvalidUpload, match='invalid binary data'):
        inspect_upload(SimpleNamespace(filename='binary.csv', file=BytesIO(b'name\x00city')))


def test_local_media_storage_keeps_keys_confined_to_private_directory(tmp_path):
    storage = MediaStorage('local', tmp_path / 'private')
    key = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    storage.put(key, b'%PDF-data', 'application/pdf')
    assert storage.get(key) == b'%PDF-data'
    storage.delete(key)
    assert not (tmp_path / 'private' / key).exists()

    with pytest.raises(ValueError, match='Invalid storage key'):
        storage.get('../private')
    with pytest.raises(ValueError, match='Invalid generated storage key'):
        storage.put('../private', b'no write', 'application/pdf')
    with pytest.raises(ValueError, match='Invalid storage key'):
        storage.delete('../private')


def test_storage_configuration_rejects_unknown_backend_and_missing_s3_bucket(
    tmp_path,
):
    with pytest.raises(StorageConfigurationError, match='must be local or s3'):
        MediaStorage('remote', tmp_path / 'media')

    storage = MediaStorage('s3', tmp_path / 'unused')
    with pytest.raises(StorageConfigurationError, match='MEDIA_S3_BUCKET'):
        storage.put('8b0b0f67-0b5a-4c86-9271-4e198971e42f', b'data', 'text/plain')


def test_s3_storage_sends_and_reads_objects_through_client_boundary(
    monkeypatch, tmp_path,
):
    calls = []
    client_options = []
    payload = b'private test object'

    class FakeS3Client:
        def put_object(self, **kwargs):
            calls.append(('put', kwargs))

        def get_object(self, **kwargs):
            calls.append(('get', kwargs))
            return {'Body': BytesIO(payload)}

        def delete_object(self, **kwargs):
            calls.append(('delete', kwargs))

    fake_boto3 = ModuleType('boto3')
    fake_boto3.client = lambda **kwargs: (
        client_options.append(kwargs) or FakeS3Client()
    )
    monkeypatch.setitem(sys.modules, 'boto3', fake_boto3)

    key = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    storage = MediaStorage(
        's3', tmp_path / 'unused', bucket='test-bucket', region='eu-west-1',
        endpoint='https://objects.example.test', access_key='test-access',
        secret_key='test-secret',
    )
    storage.put(key, payload, 'application/octet-stream')
    assert storage.get(key) == payload
    storage.delete(key)

    assert client_options == [{
        'service_name': 's3',
        'region_name': 'eu-west-1',
        'endpoint_url': 'https://objects.example.test',
        'aws_access_key_id': 'test-access',
        'aws_secret_access_key': 'test-secret',
    }] * 3
    assert calls == [
        ('put', {
            'Bucket': 'test-bucket',
            'Key': key,
            'Body': payload,
            'ContentType': 'application/octet-stream',
            'ContentDisposition': 'attachment',
        }),
        ('get', {'Bucket': 'test-bucket', 'Key': key}),
        ('delete', {'Bucket': 'test-bucket', 'Key': key}),
    ]


def test_s3_storage_reports_missing_sdk_without_exposing_import_error(
    monkeypatch, tmp_path,
):
    original_import = builtins.__import__

    def import_without_boto3(name, *args, **kwargs):
        if name == 'boto3':
            raise ImportError('SDK unavailable in test environment')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', import_without_boto3)
    storage = MediaStorage('s3', tmp_path / 'unused', bucket='test-bucket')

    with pytest.raises(StorageConfigurationError, match='Install the project dependencies'):
        storage.get('8b0b0f67-0b5a-4c86-9271-4e198971e42f')


def test_local_storage_rejects_symlinks_that_escape_private_directory(tmp_path):
    directory = tmp_path / 'private'
    directory.mkdir()
    outside = tmp_path / 'outside.bin'
    outside.write_bytes(b'unchanged')
    key = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    (directory / key).symlink_to(outside)
    storage = MediaStorage('local', directory)

    with pytest.raises(ValueError, match='escapes the media directory'):
        storage.put(key, b'overwrite attempt', 'application/octet-stream')
    with pytest.raises(ValueError, match='escapes the media directory'):
        storage.get(key)
    with pytest.raises(ValueError, match='escapes the media directory'):
        storage.delete(key)
    assert outside.read_bytes() == b'unchanged'


def test_content_validation_rejects_unsafe_destinations_and_icons(cms_session):
    home = {
        'eyebrow': 'Agency · Oman',
        'headline': 'Clear strategy.\nDistinctive content.',
        'hero_description': 'A description.',
        'primary_cta_label': 'Explore services',
        'primary_cta_href': 'javascript:alert(1)',
        'secondary_cta_label': 'Explore tools',
        'secondary_cta_href': '#free-tools',
        'services_heading': 'Services',
        'services_intro': 'Intro',
        'portfolio_heading': 'Work',
        'portfolio_intro': 'Intro',
        'resources_heading': 'Tools',
        'resources_intro': 'Intro',
        'about_heading': 'About',
        'about_description': 'Description',
        'contact_heading': 'Contact',
        'contact_description': 'Description',
    }
    with pytest.raises(ValueError, match='destination'):
        validate_content('home', home, cms_session)

    with pytest.raises(ValueError, match='icon'):
        validate_content('service', {
            'slug': 'safe-service',
            'title': 'Safe service',
            'subtitle': 'Subtitle',
            'description': 'Description',
            'icon': '<script>',
        }, cms_session)


def test_image_reference_and_default_alt_are_kept_in_the_database(cms_session):
    asset = MediaAsset(
        id='8b0b0f67-0b5a-4c86-9271-4e198971e42f',
        storage_key='8b0b0f67-0b5a-4c86-9271-4e198971e42f',
        original_filename='hero.png',
        mime_type='image/png',
        file_size=120,
        width=640,
        height=400,
        alt_text='A sample brand image',
        decorative=False,
    )
    cms_session.add(asset)
    cms_session.commit()
    assert cms_session.get(MediaAsset, asset.id).alt_text == 'A sample brand image'


def test_settings_validation_normalizes_values_and_rejects_invalid_fields(cms_session):
    image_id = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    add_asset(cms_session, image_id, 'logo.webp', 'image/webp')
    valid = {
        'agency_name': '  Mahnil Digital  ',
        'logo_asset_id': image_id,
        'description': '  Thoughtful marketing  ',
        'business_email': '  hello@example.com  ',
        'whatsapp_url': 'https://wa.me/96890000000',
        'instagram_url': '/instagram',
        'linkedin_url': '',
        'footer_text': '',
    }

    settings = validate_content('settings', valid, cms_session)
    assert settings == {
        'agency_name': 'Mahnil Digital',
        'logo_asset_id': image_id,
        'description': 'Thoughtful marketing',
        'business_email': 'hello@example.com',
        'whatsapp_url': 'https://wa.me/96890000000',
        'instagram_url': '/instagram',
        'linkedin_url': '',
        'footer_text': '',
    }

    invalid_email = dict(valid, business_email='hello.example.com')
    with pytest.raises(ValueError, match='Business email is not valid'):
        validate_content('settings', invalid_email, cms_session)

    invalid_logo = dict(valid, logo_asset_id='missing-image')
    with pytest.raises(ValueError, match='existing media asset'):
        validate_content('settings', invalid_logo, cms_session)

    add_asset(cms_session, 'text-asset', 'notes.txt', 'text/plain')
    with pytest.raises(ValueError, match='image file'):
        validate_content(
            'settings', dict(valid, logo_asset_id='text-asset'), cms_session,
        )

    with pytest.raises(ValueError, match='Agency name is required'):
        validate_content('settings', dict(valid, agency_name=' '), cms_session)
    with pytest.raises(ValueError, match='100 characters or fewer'):
        validate_content('settings', dict(valid, agency_name='A' * 101), cms_session)
    with pytest.raises(ValueError, match='not a valid URL'):
        validate_content(
            'settings', dict(valid, whatsapp_url='https://wa.me/ok\nunsafe'),
            cms_session,
        )


def test_portfolio_validation_keeps_selected_images_and_validates_project_type(
    cms_session,
):
    cover_id = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    extra_id = 'ba6d1e34-2cf4-4f77-a194-154879cc264b'
    add_asset(cms_session, cover_id, 'cover.webp', 'image/webp')
    add_asset(cms_session, extra_id, 'detail.png', 'image/png')
    form = MultiValueForm({
        'slug': '  tea-launch  ',
        'title': 'Tea launch',
        'description': 'A considered campaign.',
        'category': 'Food and drink',
        'project_type': 'concept',
        'cover_asset_id': cover_id,
        'cover_alt': 'Tea package on a table',
        'cover_decorative': 'on',
        'additional_asset_ids': ['', extra_id, '  '],
        'featured': 'true',
    })

    project = validate_content('portfolio', form, cms_session)
    assert project['slug'] == 'tea-launch'
    assert project['project_type'] == 'concept'
    assert project['cover_asset_id'] == cover_id
    assert project['additional_asset_ids'] == [extra_id]
    assert project['cover_decorative'] is True
    assert project['featured'] is True

    with pytest.raises(ValueError, match='client work or concept'):
        validate_content('portfolio', dict(form, project_type='agency'), cms_session)
    with pytest.raises(ValueError, match='lowercase letters'):
        validate_content('portfolio', dict(form, slug='bad--slug'), cms_session)
    with pytest.raises(ValueError, match='existing media asset'):
        validate_content(
            'portfolio',
            MultiValueForm(dict(form, additional_asset_ids=['missing-image'])),
            cms_session,
        )


def test_resource_validation_enforces_delivery_and_file_format_rules(cms_session):
    pdf_id = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    wrong_mime_id = 'ba6d1e34-2cf4-4f77-a194-154879cc264b'
    mismatch_id = '5b5deef6-101c-4477-a49e-68f84bcc5887'
    add_asset(cms_session, pdf_id, 'field-guide.pdf', 'application/pdf')
    add_asset(cms_session, wrong_mime_id, 'image.pdf', 'image/jpeg')
    add_asset(cms_session, mismatch_id, 'field-guide.docx', 'application/pdf')
    base = {
        'slug': 'field-guide',
        'title': 'Field guide',
        'description': 'A practical reference.',
        'category': 'Guides',
        'format': 'pdf',
        'availability': 'available',
        'cover_asset_id': '',
        'cover_alt': '',
        'cover_decorative': '',
        'file_asset_id': pdf_id,
        'external_url': '',
    }

    resource = validate_content('resource', base, cms_session)
    assert resource['format'] == 'PDF'
    assert resource['availability'] == 'available'
    assert resource['file_asset_id'] == pdf_id
    assert resource['external_url'] == ''

    external = validate_content(
        'resource',
        dict(base, availability='available', file_asset_id='',
             external_url='https://example.com/guide'),
        cms_session,
    )
    assert external['external_url'] == 'https://example.com/guide'

    coming_soon = validate_content(
        'resource', dict(base, availability='coming_soon', file_asset_id=''),
        cms_session,
    )
    assert coming_soon['availability'] == 'coming_soon'
    assert coming_soon['file_asset_id'] == ''

    with pytest.raises(ValueError, match='supported download format'):
        validate_content('resource', dict(base, format='zip'), cms_session)
    with pytest.raises(ValueError, match='availability state'):
        validate_content('resource', dict(base, availability='hidden'), cms_session)
    with pytest.raises(ValueError, match='before publishing as available'):
        validate_content('resource', dict(base, file_asset_id=''), cms_session)
    with pytest.raises(ValueError, match='either a file or an external'):
        validate_content(
            'resource', dict(base, external_url='https://example.com/guide'),
            cms_session,
        )
    with pytest.raises(ValueError, match='not an approved resource format'):
        validate_content(
            'resource', dict(base, file_asset_id=wrong_mime_id), cms_session,
        )
    with pytest.raises(ValueError, match='does not match'):
        validate_content(
            'resource', dict(base, file_asset_id=mismatch_id), cms_session,
        )


def test_content_validation_rejects_unknown_kind_and_malformed_home_headline(
    cms_session,
):
    with pytest.raises(ValueError, match='Unknown content type'):
        validate_content('unknown', {}, cms_session)

    with cms_session.begin():
        seed_records(cms_session)
        home = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'home')
        )
        invalid_home = dict(home.draft_data, headline='Line one\nLine two\nLine three')

    with pytest.raises(ValueError, match='at most two lines'):
        validate_content('home', invalid_home, cms_session)

    with pytest.raises(ValueError, match='required'):
        _url('', 'Primary button destination', optional=False)
    with pytest.raises(ValueError, match='must reference an existing media asset'):
        _asset(cms_session, 'does-not-exist', 'Hero visual')
    with pytest.raises(ValueError, match='Visual is required'):
        _asset(cms_session, '', 'Visual', optional=False)


def test_service_validation_returns_normalized_service_fields(cms_session):
    service = validate_content('service', {
        'slug': '  Brand-Strategy  ',
        'title': '  Brand strategy  ',
        'subtitle': '  A clear point of view  ',
        'description': 'Help customers understand what makes the brand distinct.',
        'icon': 'compass',
    }, cms_session)

    assert service == {
        'slug': 'brand-strategy',
        'title': 'Brand strategy',
        'subtitle': 'A clear point of view',
        'description': 'Help customers understand what makes the brand distinct.',
        'icon': 'compass',
    }


def test_record_status_reports_archived_and_unpublished_draft_states(cms_session):
    with cms_session.begin():
        seed_records(cms_session)
        service = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'service')
        )
        service.archived = True

    assert record_status(service) == 'Archived'

    service.archived = False
    service.published_data = None
    assert record_status(service) == 'Draft'


def test_referenced_assets_filter_hidden_and_empty_snapshots(cms_session):
    asset_id = '8b0b0f67-0b5a-4c86-9271-4e198971e42f'
    with cms_session.begin():
        seed_records(cms_session)
        service = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'service')
        )
        service.draft_data = {}
        service.published_data = {'cover_asset_id': asset_id}
        service.published_visible = False

    assert asset_id in referenced_asset_ids(cms_session)
    assert asset_id not in referenced_asset_ids(cms_session, published_only=True)

    service.draft_data = {}
    service.published_data = {}
    assert referenced_asset_ids(cms_session) == set()


def test_decorative_portfolio_and_resource_covers_have_empty_alt_text(cms_session):
    with cms_session.begin():
        seed_records(cms_session)
        project = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'portfolio')
        )
        resource = cms_session.scalar(
            select(CMSRecord).where(CMSRecord.kind == 'resource')
        )
        project.published_data = dict(
            project.published_data,
            cover_alt='Decorative cover description',
            cover_decorative=True,
        )
        resource.published_data = dict(
            resource.published_data,
            cover_alt='Decorative resource description',
            cover_decorative=True,
        )

    page = public_homepage(cms_session)
    assert page['projects'][0]['cover_alt'] == ''
    assert page['tools'][0]['cover_alt'] == ''
