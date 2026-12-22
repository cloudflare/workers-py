"""Durable Objects backend tests executed inside workerd."""

# pyright: reportMissingImports=false

import pytest
from django.db import connections

DO_BACKEND = connections["do"]


async def get_do_stub(env):
    namespace = env.DO_STORAGE
    object_id = namespace.idFromName("django-cf-backend-tests")
    return namespace.get(object_id)


class TestDODatabaseWrapperConfiguration:
    def test_vendor_name(self):
        from django_cf.db.backends.do.base import DatabaseWrapper

        assert DatabaseWrapper.vendor == "sqlite"
        assert DatabaseWrapper.display_name == "DO"

    def test_get_connection_params_returns_empty(self):
        assert DO_BACKEND.get_connection_params() == {}


class TestDOStorageInitialization:
    @pytest.mark.asyncio
    async def test_storage_module_exists(self, env):
        stub = await get_do_stub(env)
        await stub.test_storage_is_configured()

    @pytest.mark.asyncio
    async def test_run_query_uses_configured_storage(self, env):
        stub = await get_do_stub(env)
        await stub.test_run_query_uses_configured_storage()


class TestDOQueryExecution:
    @pytest.mark.asyncio
    async def test_read_query_uses_raw(self, env):
        stub = await get_do_stub(env)
        await stub.test_read_query_uses_raw()


class TestDOExceptionHandling:
    @pytest.mark.asyncio
    async def test_run_query_lets_binding_errors_propagate(self, env):
        stub = await get_do_stub(env)
        await stub.test_binding_errors_propagate()
