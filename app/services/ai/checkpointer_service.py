from collections import OrderedDict
from urllib.parse import urlparse, urlunparse
from app.services.ai.vector_service import _build_tenant_db_url
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
import asyncio
import logging
from psycopg_pool import AsyncConnectionPool
from psycopg.rows import dict_row
from psycopg import OperationalError
from langgraph.checkpoint.base import BaseCheckpointSaver

logger = logging.getLogger(__name__)


def _build_psycopg_url(tenant_db_name: str) -> str:
    url = _build_tenant_db_url(tenant_db_name)
    parsed = urlparse(url)
    scheme = parsed.scheme.split("+")[0]
    return urlunparse(parsed._replace(scheme=scheme))

class TenantSaver(BaseCheckpointSaver):
    _cache = OrderedDict()   
    _locks = {}              
    _maxsize = 32

    def __init__(self, saver: AsyncPostgresSaver, pool: AsyncConnectionPool, tenant_db_name: str):
        super().__init__()
        self._saver = saver
        self._pool = pool
        self._tenant_db_name = tenant_db_name

    async def aget_tuple(self, config, **kwargs):
        for attempt in range(2):
            try:
                return await self._saver.aget_tuple(config, **kwargs)
            except OperationalError as e:
                if attempt == 0:
                    logger.warning("TenantSaver.aget_tuple: stale connection for %s, recreating — %s", self._tenant_db_name, e)
                    await self._evict_and_recreate()
                    continue
                raise
    
    async def alist(self, config, **kwargs):
        async for item in self._saver.alist(config, **kwargs):
            yield item

    async def aput(self, config, checkpoint, metadata, new_versions=None, **kwargs):
        for attempt in range(2):
            try:
                return await self._saver.aput(config, checkpoint, metadata, new_versions, **kwargs)
            except OperationalError as e:
                if attempt == 0:
                    logger.warning("TenantSaver.aput: stale connection for %s, recreating — %s", self._tenant_db_name, e)
                    await self._evict_and_recreate()
                    continue
                raise

    async def aput_writes(self, config, writes, task_id, **kwargs):
        for attempt in range(2):
            try:
                return await self._saver.aput_writes(config, writes, task_id, **kwargs)
            except OperationalError as e:
                if attempt == 0:
                    logger.warning("TenantSaver.aput_writes: stale connection for %s, recreating — %s", self._tenant_db_name, e)
                    await self._evict_and_recreate()
                    continue
                raise
    
    async def adelete(self, thread_id: str, **kwargs):
        return await self._saver.adelete_thread(thread_id, **kwargs)

    async def _evict_and_recreate(self):
        """Evict this tenant from cache and rebuild internal saver/pool."""
        logger.info("[TenantSaver] Evicting and recreating pool for tenant=%s", self._tenant_db_name)
        # Close the old pool gracefully
        try:
            await self._pool.close()
        except Exception:
            pass

        # Remove from cache so create() builds fresh
        self._cache.pop(self._tenant_db_name, None)

        # Rebuild and update self in-place
        fresh = await self.__class__.create(self._tenant_db_name)
        self._saver = fresh._saver
        self._pool = fresh._pool
        logger.info("[TenantSaver] Pool recreated for tenant=%s", self._tenant_db_name)

    @classmethod
    async def create(cls, tenant_db_name: str):
        if tenant_db_name in cls._cache:
            cls._cache.move_to_end(tenant_db_name)
            logger.info("[TenantSaver] Cache hit for tenant=%s", tenant_db_name)
            return cls._cache[tenant_db_name]

        if tenant_db_name not in cls._locks:
            cls._locks[tenant_db_name] = asyncio.Lock()

        async with cls._locks[tenant_db_name]:
            if tenant_db_name in cls._cache:
                cls._cache.move_to_end(tenant_db_name)
                logger.info("[TenantSaver] Cache hit (post-lock) for tenant=%s", tenant_db_name)
                return cls._cache[tenant_db_name]

            logger.info("[TenantSaver] Creating new pool and saver for tenant=%s", tenant_db_name)
            url = _build_psycopg_url(tenant_db_name)
            pool = AsyncConnectionPool(
                conninfo=url, 
                max_size=10,
                max_idle=300,
                reconnect_timeout=5,
                check=AsyncConnectionPool.check_connection,
                kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
                open=False
            )
            await pool.open(wait=True)
            
            saver = AsyncPostgresSaver(conn=pool)
            await saver.setup()

            if len(cls._cache) >= cls._maxsize:
                old_tenant, old_instance = cls._cache.popitem(last=False)
                logger.info("[TenantSaver] Cache full — evicting oldest tenant=%s", old_tenant)
                if old_instance._pool:
                    await old_instance._pool.close()

            instance = cls(saver, pool, tenant_db_name)
            cls._cache[tenant_db_name] = instance
            logger.info("[TenantSaver] Saver ready for tenant=%s (cache size=%d)", tenant_db_name, len(cls._cache))

            return instance

    def __getattr__(self, name):
        return getattr(self._saver, name)

