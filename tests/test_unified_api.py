from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.app.api import frontend, knowledge_bases
from backend.app.db.base import Base
from backend.app.db.models import KnowledgeBase, Tenant, User
from backend.app.db.session import create_session_factory
from backend.app.unified import _workspace_environment, create_unified_app


def test_unified_api_routes_to_each_workspaces_database_and_keeps_paths(tmp_path):
    events = []
    ids = {}

    def workspace(name):
        @asynccontextmanager
        async def lifespan(app):
            engine = create_engine(f"sqlite:///{(tmp_path / (name + '.sqlite')).as_posix()}")
            events.append((name, 'start'))
            try:
                Base.metadata.create_all(engine)
                app.state.database_session_factory = create_session_factory(engine)
                app.state.oidc_token_verifier = SimpleNamespace(verify=lambda token: SimpleNamespace(subject=token))
                app.state.settings = SimpleNamespace(
                    oidc_issuer='https://login.example.test/realms/workspace', oidc_frontend_client_id='test-client',
                    max_upload_bytes=1024, unified_workspace_navigation=True,
                )
                tenant_id = uuid4()
                ids[name] = uuid4()
                with app.state.database_session_factory.begin() as session:
                    session.add(Tenant(id=tenant_id, name=name))
                    session.flush()
                    session.add_all([
                        User(tenant_id=tenant_id, external_subject='same-account', name='用户'),
                        KnowledgeBase(id=ids[name], tenant_id=tenant_id, name=name, visibility='company'),
                    ])
                    if name == 'erp':
                        session.add(User(tenant_id=tenant_id, external_subject='erp-only', name='ERP 用户'))
                yield
            finally:
                engine.dispose()
                events.append((name, 'stop'))

        app = FastAPI(lifespan=lifespan)
        app.include_router(frontend.router)
        app.include_router(knowledge_bases.router)
        return app

    names = ('knowledge', 'erp', 'mes')
    app = create_unified_app({name: workspace(name) for name in names})
    same_account = {'Authorization': 'Bearer same-account'}
    erp_only = {'Authorization': 'Bearer erp-only'}
    with TestClient(app) as client:
        for name, path in zip(names, ('', '/erp', '/mes'), strict=True):
            assert client.get(f'{path}/').status_code == 200
            config = client.get(f'{path}/ui/config').json()
            assert config['base_path'] == path
            assert config['workspaces'] == []
            bases = client.get(f'{path}/api/knowledge-bases', headers=same_account)
            assert bases.status_code == 200
            assert [item['name'] for item in bases.json()['items']] == [name]
        assert client.get('/erp/api/knowledge-bases', headers=erp_only).status_code == 200
        assert client.get('/mes/api/knowledge-bases', headers=erp_only).status_code == 403
        assert client.get(f'/mes/api/knowledge-bases/{ids["erp"]}/documents', headers=same_account).status_code == 403
        redirect = client.get('/erp?next=qa', follow_redirects=False)
        assert redirect.status_code == 308 and redirect.headers['location'] == '/erp/?next=qa'

    assert events[:3] == [('erp', 'start'), ('mes', 'start'), ('knowledge', 'start')]
    assert events[3:] == [('knowledge', 'stop'), ('mes', 'stop'), ('erp', 'stop')]


def test_workspace_environment_preserves_raw_values_and_separates_overrides(tmp_path):
    erp = tmp_path / 'erp.env'
    erp.write_text('DATABASE_URL=postgresql://erp\nREDIS_URL=redis://erp\nERP_TOKEN=a${token}#literal\nDOCUMENT_STORAGE_DIR=/legacy\n', encoding='utf-8')
    mes = tmp_path / 'mes.env'
    mes.write_text('DATABASE_URL=postgresql://mes\nREDIS_URL=redis://mes\nMES_TOKEN=only-mes\n', encoding='utf-8')
    process = {
        'DASHSCOPE_MODEL': 'common-model', 'UNIFIED_ERP_ENV_FILE': str(erp), 'UNIFIED_MES_ENV_FILE': str(mes),
        'UNIFIED_ERP_DOCUMENT_STORAGE_DIR': '/mnt/erp', 'UNIFIED_MES_DOCUMENT_STORAGE_DIR': '/mnt/mes',
    }

    erp_env = _workspace_environment('erp', process)
    mes_env = _workspace_environment('mes', process)
    assert erp_env['DATABASE_URL'] == 'postgresql://erp' and mes_env['DATABASE_URL'] == 'postgresql://mes'
    assert erp_env['DOCUMENT_STORAGE_DIR'] == '/mnt/erp' and mes_env['DOCUMENT_STORAGE_DIR'] == '/mnt/mes'
    assert erp_env['ERP_TOKEN'] == 'a${token}#literal' and 'ERP_TOKEN' not in mes_env
    assert 'MES_TOKEN' not in erp_env and 'DOCUMENT_STORAGE_DIR' not in process
    assert erp_env['DASHSCOPE_MODEL'] == mes_env['DASHSCOPE_MODEL'] == 'common-model'

    mes.write_text('REDIS_URL=redis://mes\n', encoding='utf-8')
    with pytest.raises(RuntimeError, match='DATABASE_URL'):
        _workspace_environment('mes', {**process, 'DATABASE_URL': 'postgresql://common'})
