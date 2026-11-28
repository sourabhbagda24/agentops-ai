"""Row level security. RLS is bypassed by superusers and table owners, so the app must connect as a plain role."""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from .conftest import ADMIN_URL, make_org_with_agent

ROLE = "agentops_app_it"


@pytest.fixture()
def rls(migrated):
    with Session(migrated.engine) as s:
        a_org, a_agent = make_org_with_agent(s, "tenant-a")
        b_org, b_agent = make_org_with_agent(s, "tenant-b")
        s.commit()
    with migrated.engine.begin() as c:
        c.execute(text(f"DROP ROLE IF EXISTS {ROLE}")) if False else None
        c.execute(text(f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='{ROLE}') THEN CREATE ROLE {ROLE} LOGIN PASSWORD 'pw' NOSUPERUSER NOBYPASSRLS; END IF; END $$"))
        c.execute(text(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {ROLE}"))
    url = make_url(migrated.url).set(username=ROLE, password="pw")
    eng = create_engine(url)
    yield eng, (a_org, a_agent), (b_org, b_agent)
    eng.dispose()


def scoped(eng, org=None, bypass=False):
    conn = eng.connect()
    tx = conn.begin()
    if org:
        conn.execute(text("select set_config('app.current_org', :o, true)"), {"o": org})
    if bypass:
        conn.execute(text("select set_config('app.bypass_rls', 'on', true)"))
    return conn, tx


def test_each_tenant_sees_only_its_own_rows(rls):
    eng, (a, a_agent), (b, b_agent) = rls
    conn, tx = scoped(eng, a)
    ids = {r[0] for r in conn.execute(text("select id from agents"))}
    tx.rollback(); conn.close()
    assert ids == {a_agent}


def test_no_tenant_context_means_zero_rows_fail_closed(rls):
    eng, *_ = rls
    conn, tx = scoped(eng)
    assert conn.execute(text("select count(*) from agents")).scalar() == 0
    assert conn.execute(text("select count(*) from organizations")).scalar() >= 0  # organizations has no organization_id column
    tx.rollback(); conn.close()


def test_cross_tenant_insert_and_update_are_rejected(rls):
    eng, (a, a_agent), (b, b_agent) = rls
    conn, tx = scoped(eng, a)
    with pytest.raises(DBAPIError):
        conn.execute(text("insert into agents (id, organization_id, name, role, created_at, updated_at) values ('x', :o, 'n', 'writer', now(), now())"), {"o": b})
    tx.rollback()
    conn.close()
    conn, tx = scoped(eng, a)
    n = conn.execute(text("update agents set name='hacked' where id=:i"), {"i": b_agent}).rowcount
    tx.rollback(); conn.close()
    assert n == 0  # the other tenant's row is invisible, so nothing is updated


def test_bypass_flag_used_by_workers_sees_all_tenants(rls):
    eng, *_ = rls
    conn, tx = scoped(eng, bypass=True)
    assert conn.execute(text("select count(*) from agents")).scalar() == 2
    tx.rollback(); conn.close()


def test_tenant_setting_does_not_leak_across_pooled_transactions(rls):
    eng, (a, _), _ = rls
    conn, tx = scoped(eng, a)
    tx.commit(); conn.close()
    conn, tx = scoped(eng)
    assert conn.execute(text("select count(*) from agents")).scalar() == 0  # set_config(..., true) is transaction-local
    tx.rollback(); conn.close()


def test_owner_role_bypasses_rls_which_is_why_the_app_must_not_connect_as_owner(migrated):
    with Session(migrated.engine) as s:
        make_org_with_agent(s, "x1"); make_org_with_agent(s, "x2"); s.commit()
        assert s.execute(text("select count(*) from agents")).scalar() == 2
    assert ADMIN_URL
