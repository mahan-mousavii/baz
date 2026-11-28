from pathlib import Path
import runpy
from types import SimpleNamespace

from sqlalchemy import select
from yhttp.ext.dbmanager.migration import Migrator

import mahnil
from mahnil.common.models import CMSRecord


def test_seed_command_inserts_records_once_and_preserves_existing_edits(
    freshdb, capsys,
):
    app = mahnil.app
    previous_url = app.settings.db.url
    app.settings |= f'db:\n  url: {freshdb}\n'

    try:
        app.db.connect()
        try:
            app.db.create_objects()
        finally:
            app.db.disconnect()

        runpy.run_module('mahnil.seed_content', run_name='__main__')
        assert capsys.readouterr().out.strip() == (
            'Inserted 11 initial CMS records; existing edits were preserved.'
        )

        app.db.connect()
        try:
            with app.db.session() as session:
                with session.begin():
                    home = session.scalar(
                        select(CMSRecord).where(CMSRecord.kind == 'home')
                    )
                    home.draft_data = dict(
                        home.draft_data,
                        hero_description='Administrator edit to preserve',
                    )
        finally:
            app.db.disconnect()

        runpy.run_module('mahnil.seed_content', run_name='__main__')
        assert capsys.readouterr().out.strip() == (
            'Inserted 0 initial CMS records; existing edits were preserved.'
        )

        app.db.connect()
        try:
            with app.db.session() as session:
                home = session.scalar(
                    select(CMSRecord).where(CMSRecord.kind == 'home')
                )
                assert home.draft_data['hero_description'] == (
                    'Administrator edit to preserve'
                )
                assert session.scalar(
                    select(CMSRecord.id).where(CMSRecord.kind == 'home')
                )
        finally:
            app.db.disconnect()
    finally:
        if app.db.engine is not None:
            app.db.disconnect()
        app.settings |= f'db:\n  url: {previous_url}\n'


def test_initial_cms_migration_creates_and_drops_its_schema(freshdb):
    migration_dir = Path(__file__).parents[1] / 'mahnil' / 'dbmigration'
    migrator = Migrator(
        freshdb,
        SimpleNamespace(directory=str(migration_dir), versiontable='yhttp_version'),
    )

    with migrator:
        assert not any(
            migrator.db.table_exists(table)
            for table in (
                'cms_records', 'cms_media_assets', 'cms_admin_auth_state',
            )
        )
        assert migrator.upgrade() == 1
        assert migrator.dbversion() == 1
        assert all(
            migrator.db.table_exists(table)
            for table in (
                'cms_records', 'cms_media_assets', 'cms_admin_auth_state',
            )
        )
        with migrator.db.select(
            'SELECT id, failures FROM cms_admin_auth_state'
        ) as cursor:
            assert cursor.fetchall() == [(1, 0)]

        assert migrator.downgrade(0) == 0
        assert migrator.dbversion() == 0
        assert not any(
            migrator.db.table_exists(table)
            for table in (
                'cms_records', 'cms_media_assets', 'cms_admin_auth_state',
            )
        )
