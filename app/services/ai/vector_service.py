from collections import OrderedDict
import threading
from urllib.parse import urlparse, urlunparse

from langchain_core.documents import Document
from langchain_postgres import PGVector
from langchain.embeddings import init_embeddings
from langchain_classic.retrievers.contextual_compression import ContextualCompressionRetriever
from langchain_community.retrievers import BM25Retriever
from langchain_core.retrievers import BaseRetriever
from langchain_cohere import CohereRerank
from langchain_experimental.text_splitter import SemanticChunker
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.tools import tool
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import create_async_engine

import dotenv
import os
import asyncio
import logging
import psycopg
import uuid
import fitz

dotenv.load_dotenv()

logger = logging.getLogger(__name__)

_EMBEDDING_MODEL = None
_COMPRESSOR_MODEL = None


def _get_embedding_model():
    global _EMBEDDING_MODEL
    if _EMBEDDING_MODEL is None:
        _EMBEDDING_MODEL = init_embeddings(model="text-embedding-3-large", provider="openai")
    return _EMBEDDING_MODEL


def _get_compressor_model():
    global _COMPRESSOR_MODEL
    if _COMPRESSOR_MODEL is None:
        _COMPRESSOR_MODEL = CohereRerank(model="rerank-v3.5", top_n=8)
    return _COMPRESSOR_MODEL

EMBEDDING_MODEL = property(_get_embedding_model)  # backwards-compat alias — not used directly
COMPRESSOR_MODEL = property(_get_compressor_model)

def _get_parser_client():
    from llama_cloud import AsyncLlamaCloud
    return AsyncLlamaCloud(api_key=os.environ["LLAMA_CLOUD_API_KEY"])

_SEMANTIC_SPLITTER = None
_RECURSIVE_SPLITTER = None

def _get_semantic_splitter():
    global _SEMANTIC_SPLITTER
    if _SEMANTIC_SPLITTER is None:
        _SEMANTIC_SPLITTER = SemanticChunker(
            _get_embedding_model(),
            min_chunk_size=350,
            buffer_size=3,
            breakpoint_threshold_type="percentile",
            breakpoint_threshold_amount=90,
        )
    return _SEMANTIC_SPLITTER

def _get_recursive_splitter():
    global _RECURSIVE_SPLITTER
    if _RECURSIVE_SPLITTER is None:
        _RECURSIVE_SPLITTER = RecursiveCharacterTextSplitter(
            chunk_size=1000,
            chunk_overlap=200,
        )
    return _RECURSIVE_SPLITTER


def _build_tenant_db_url(tenant_db_name: str) -> str:
    from app.core.settings import get_settings
    from app.db.session import _normalize_sync_url
    settings = get_settings()
    parsed = urlparse(_normalize_sync_url(settings.database_url))
    new_path = "/" + tenant_db_name
    return urlunparse(parsed._replace(path=new_path))

class ListRetriever(BaseRetriever):
    docs: list[Document]

    def _get_relevant_documents(self, query: str, *, run_manager=None):
        return self.docs


class VectorService:
    def __init__(self, tenant_connection):
        self.vectorstore = PGVector(
            connection=tenant_connection,
            collection_name="documents",
            embeddings=_get_embedding_model(),
        )
        self.vectorstore.create_collection()
        
    async def aingest_docs(self, documents: list[Document], batch_size: int = 100):
        logger.info("[VectorService] Ingesting %d documents in batches of %d", len(documents), batch_size)
        semaphore = asyncio.Semaphore(5)

        async def process(batch):
            async with semaphore:
                try:
                    await asyncio.to_thread(self.vectorstore.add_documents, batch)
                    logger.info("[VectorService] Ingested batch of %d docs", len(batch))
                except Exception as e:
                    logger.error("[VectorService] Failed to ingest batch: %s", str(e), exc_info=True)
                    raise

        tasks = []
        for i in range(0, len(documents), batch_size):
            batch = documents[i:i + batch_size]
            tasks.append(process(batch))

        await asyncio.gather(*tasks)
        logger.info("[VectorService] All batches ingested successfully")
    
    def _merge_results(self, dense, sparse, k=60, top_k=50):
        """
        Reciprocal Rank Fusion (RRF)
        """

        scores = {}
        doc_map = {}

        def get_id(doc):
            return doc.metadata.get("chunk_index")

        def add(results):
            for rank, doc in enumerate(results):
                doc_id = get_id(doc)
                if doc_id is None:
                    continue

                if doc_id not in doc_map:
                    doc_map[doc_id] = doc

                scores[doc_id] = scores.get(doc_id, 0) + 1 / (k + rank + 1)

        add(dense)
        add(sparse)

        ranked_ids = sorted(scores.keys(), key=lambda x: scores[x], reverse=True)

        return [doc_map[doc_id] for doc_id in ranked_ids[:top_k]]  
    
    def _list_to_retriever(self, docs):
        return ListRetriever(docs=docs)
    
    async def asearch(self, query: str, filter: dict = None):
        logger.info("[VectorService] Hybrid search — filter=%s", filter)
        try:
            retriever = self.vectorstore.as_retriever(
                search_kwargs={
                    "k": 50,  
                    "filter": filter,
                }
            )

            dense_results = await asyncio.to_thread(retriever.invoke, query)
            logger.info("[VectorService] Dense results: %d docs", len(dense_results))
            
            if not dense_results:
                return []

            bm25 = BM25Retriever.from_documents(dense_results)
            bm25.k = 25

            sparse_results = await asyncio.to_thread(bm25.invoke, query)
            logger.info("[VectorService] Sparse (BM25) results: %d docs", len(sparse_results))

            hybrid_results = self._merge_results(dense_results, sparse_results)
            logger.info("[VectorService] Hybrid (RRF) results: %d docs", len(hybrid_results))

            rerank = ContextualCompressionRetriever(
                base_compressor=_get_compressor_model(),
                base_retriever=self._list_to_retriever(hybrid_results),
            )
            result = await rerank.ainvoke(query)
            logger.info("[VectorService] Reranked results: %d docs", len(result))
            return result
        except (psycopg.OperationalError, Exception) as e:
            if isinstance(e, psycopg.OperationalError):
                logger.warning("[VectorService] Stale DB connection during search, invalidating cache — %s", e)
                raise
            logger.error("[VectorService] Search failed: %s", str(e), exc_info=True)
            raise

    def split_docs(self, docs: list[Document]):
        logger.info("[VectorService] Splitting %d docs", len(docs))
        try:
            semantic_docs = _get_semantic_splitter().split_documents(docs)
            recursive_docs = _get_recursive_splitter().split_documents(semantic_docs)

            for index, chunk in enumerate(recursive_docs):
                chunk.metadata["chunk_index"] = index
                chunk.metadata["chunk_id"] = str(uuid.uuid4())

            logger.info("[VectorService] Split into %d chunks", len(recursive_docs))
            return recursive_docs
        except Exception as e:
            logger.error("[VectorService] split_docs failed: %s", str(e), exc_info=True)
            raise

    async def asplit_docs(self, docs: list[Document]):
        return await asyncio.to_thread(self.split_docs, docs)
    
    async def aparse_pymupdf(self, doc_id: str, project_id: str, path: str, file_name: str, file_path: str, version: int = 1):
        logger.info("[VectorService] Parsing file '%s' with PyMuPDF for doc_id=%s", file_name, doc_id)
        try:
            content = ''
            cnt = 0
            doc = fitz.open(path)
    
            for page in doc:
                cnt += 1
                content += page.get_text()

            logger.info("[VectorService] Parsed %d pages from '%s'", cnt, file_name)
            return cnt, [
                Document(
                    metadata={
                        "document_id": doc_id,
                        "project_id": project_id,
                        "file_name": file_name,
                        "version": str(version),
                        "path": file_path,
                    },
                    page_content=content,
                )
            ]

        except Exception as e:
            logger.error("[VectorService] aparse_pymupdf failed for '%s': %s", file_name, str(e), exc_info=True)
            raise

    async def aparse_file(self, doc_id: str, project_id: str, path: str, file_name: str, file_path: str, version: int = 1):
        try:
            result = await _get_parser_client().parsing.parse(
                upload_file=path,
                tier="cost_effective",
                version="latest",
                disable_cache=True,
                output_options={
                    "markdown": {
                        "tables": {
                            "output_tables_as_markdown": True,
                        },
                    }
                },
                processing_options={
                    "ocr_parameters": {
                        "languages": ["ko", "en"],
                    }
                },
                processing_control={
                    "timeouts": {"base_in_seconds": 600},
                },
                expand=["markdown"],
            )

            content = ""
            cnt = 0

            for i, page in enumerate(result.markdown.pages):
                content += page.markdown
                cnt += 1

            return cnt, [
                Document(
                    metadata={
                        "document_id": doc_id,
                        "project_id": project_id,
                        "file_name": file_name,
                        "version": str(version),
                        "path": file_path,
                    },
                    page_content=content,
                )
            ]
        except Exception as e:
            raise

    async def aparse_docx(self, doc_id: str, project_id: str, path: str, file_name: str, file_path: str, version: int = 1):
        logger.info("[VectorService] Parsing DOCX '%s' for doc_id=%s", file_name, doc_id)
        try:
            from docx import Document as DocxDocument

            def _extract():
                doc = DocxDocument(path)
                return "\n".join(para.text for para in doc.paragraphs)

            content = await asyncio.to_thread(_extract)
            logger.info("[VectorService] Parsed DOCX '%s' (%d chars)", file_name, len(content))
            return 1, [
                Document(
                    metadata={
                        "document_id": doc_id,
                        "project_id": project_id,
                        "file_name": file_name,
                        "version": str(version),
                        "path": file_path,
                    },
                    page_content=content,
                )
            ]
        except Exception as e:
            logger.error("[VectorService] aparse_docx failed for '%s': %s", file_name, str(e), exc_info=True)
            raise

    async def aparse_pptx(self, doc_id: str, project_id: str, path: str, file_name: str, file_path: str, version: int = 1):
        logger.info("[VectorService] Parsing PPTX '%s' for doc_id=%s", file_name, doc_id)
        try:
            from pptx import Presentation

            def _extract():
                prs = Presentation(path)
                texts = []
                for slide in prs.slides:
                    for shape in slide.shapes:
                        if hasattr(shape, "text"):
                            texts.append(shape.text)
                return "\n".join(texts)

            content = await asyncio.to_thread(_extract)
            def _count():
                return len(Presentation(path).slides)
            slide_count = await asyncio.to_thread(_count)
            logger.info("[VectorService] Parsed PPTX '%s' (%d slides)", file_name, slide_count)
            return slide_count, [
                Document(
                    metadata={
                        "document_id": doc_id,
                        "project_id": project_id,
                        "file_name": file_name,
                        "version": str(version),
                        "path": file_path,
                    },
                    page_content=content,
                )
            ]
        except Exception as e:
            logger.error("[VectorService] aparse_pptx failed for '%s': %s", file_name, str(e), exc_info=True)
            raise

    async def aparse_hwp(self, doc_id: str, project_id: str, path: str, file_name: str, file_path: str, version: int = 1):
        logger.info("[VectorService] Parsing HWP '%s' for doc_id=%s", file_name, doc_id)
        try:
            import olefile
            import zlib
            import struct

            def _extract_text_from_bodytext(ole: olefile.OleFileIO) -> str:
                """Extract text from BodyText/Section* streams by parsing HWP binary records."""
                texts = []
                section_idx = 0
                while True:
                    stream_name = f"BodyText/Section{section_idx}"
                    if not ole.exists(stream_name):
                        break
                    raw = ole.openstream(stream_name).read()
                    try:
                        raw = zlib.decompress(raw, -15)
                    except zlib.error:
                        pass  # not compressed
                    pos = 0
                    while pos < len(raw) - 4:
                        header = struct.unpack_from("<I", raw, pos)[0]
                        tag_id = header & 0x3FF
                        size = (header >> 20) & 0xFFF
                        if size == 0xFFF:
                            if pos + 8 > len(raw):
                                break
                            size = struct.unpack_from("<I", raw, pos + 4)[0]
                            pos += 8
                        else:
                            pos += 4
                        if pos + size > len(raw):
                            break
                        # Tag 67 = HWPTAG_PARA_TEXT
                        if tag_id == 67:
                            data = raw[pos:pos + size]
                            text_chars = []
                            i = 0
                            while i < len(data) - 1:
                                code = struct.unpack_from("<H", data, i)[0]
                                i += 2
                                if code < 32:
                                    # Control characters: skip inline extended controls (8 extra bytes)
                                    if code in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23):
                                        if code not in (0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31):
                                            i += 14  # extended control: 14 additional bytes
                                    if code == 13 or code == 10:
                                        text_chars.append("\n")
                                else:
                                    text_chars.append(chr(code))
                            paragraph_text = "".join(text_chars).strip()
                            if paragraph_text:
                                texts.append(paragraph_text)
                        pos += size
                    section_idx += 1
                return "\n".join(texts)

            def _extract():
                ole = olefile.OleFileIO(path)
                try:
                    content = _extract_text_from_bodytext(ole)
                    # Fallback to PrvText if BodyText extraction yielded nothing
                    if not content.strip() and ole.exists("PrvText"):
                        prvtext = ole.openstream("PrvText").read()
                        content = prvtext.decode("utf-16le", errors="replace")
                    return content
                finally:
                    ole.close()

            content = await asyncio.to_thread(_extract)
            logger.info("[VectorService] Parsed HWP '%s' (%d chars)", file_name, len(content))
            return 1, [
                Document(
                    metadata={
                        "document_id": doc_id,
                        "project_id": project_id,
                        "file_name": file_name,
                        "path": file_path,
                        "version": str(version),
                    },
                    page_content=content,
                )
            ]
        except Exception as e:
            logger.error("[VectorService] aparse_hwp failed for '%s': %s", file_name, str(e), exc_info=True)
            raise

    async def aparse_hwpx(self, doc_id: str, project_id: str, path: str, file_name: str, file_path: str, version: int = 1):
        logger.info("[VectorService] Parsing HWPX '%s' for doc_id=%s", file_name, doc_id)
        try:
            import zipfile
            import xml.etree.ElementTree as ET

            def _extract():
                texts = []
                with zipfile.ZipFile(path, "r") as zf:
                    section_files = sorted(
                        n for n in zf.namelist()
                        if n.startswith("Contents/section") and n.endswith(".xml")
                    )
                    for sf in section_files:
                        with zf.open(sf) as f:
                            tree = ET.parse(f)
                            root = tree.getroot()
                            # Try namespace-aware extraction first (hp:t tags)
                            ns = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
                            t_elements = root.findall(".//hp:t", ns)
                            if t_elements:
                                for elem in t_elements:
                                    if elem.text and elem.text.strip():
                                        texts.append(elem.text.strip())
                            else:
                                # Fallback: extract all text content
                                for elem in root.iter():
                                    if elem.text and elem.text.strip():
                                        texts.append(elem.text.strip())
                return "\n".join(texts)

            content = await asyncio.to_thread(_extract)
            logger.info("[VectorService] Parsed HWPX '%s' (%d chars)", file_name, len(content))
            return 1, [
                Document(
                    metadata={
                        "document_id": doc_id,
                        "project_id": project_id,
                        "file_name": file_name,
                        "path": file_path,
                        "version": str(version),
                    },
                    page_content=content,
                )
            ]
        except Exception as e:
            logger.error("[VectorService] aparse_hwpx failed for '%s': %s", file_name, str(e), exc_info=True)
            raise

    async def aparse_by_extension(self, doc_id: str, project_id: str, path: str, file_name: str, file_path:str, version: int = 1):
        """Dispatch to the correct parser based on the file extension."""
        ext = os.path.splitext(file_name)[1].lower()
        if ext == ".pdf":
            return await self.aparse_pymupdf(doc_id, project_id, path, file_name, file_path, version)
        elif ext == ".docx":
            return await self.aparse_docx(doc_id, project_id, path, file_name, file_path, version)
        elif ext == ".pptx":
            return await self.aparse_pptx(doc_id, project_id, path, file_name, file_path, version)
        elif ext == ".hwp":
            return await self.aparse_hwp(doc_id, project_id, path, file_name, file_path, version)
        elif ext == ".hwpx":
            return await self.aparse_hwpx(doc_id, project_id, path, file_name, file_path, version)
        else:
            raise ValueError(f"Unsupported file type: '{ext}'. Allowed: .pdf, .docx, .pptx, .hwp, .hwpx")

class RegulationVectorService:
    # Cap concurrent regulation searches to avoid DB / embedding-API saturation
    _semaphore: asyncio.Semaphore | None = None
    _SEMAPHORE_SIZE = 20

    def __init__(self, regulation_connection):
        self.regulation_store = PGVector(
            connection=regulation_connection,
            collection_name="regulations",
            embeddings=_get_embedding_model(),
            create_extension=False
        )

        self.retriever = self.regulation_store.as_retriever(
                search_kwargs={
                    "k": 20
                }
            )

    @classmethod
    def _get_semaphore(cls) -> asyncio.Semaphore:
        if cls._semaphore is None:
            cls._semaphore = asyncio.Semaphore(cls._SEMAPHORE_SIZE)
        return cls._semaphore
    
    def _list_to_retriever(self, docs):
        return ListRetriever(docs=docs)
    
    def _merge_results(self, dense, sparse, k=60, top_k=20):

        scores = {}
        doc_map = {}

        def get_id(doc):
            return hash(doc.page_content)

        def add(results):
            for rank, doc in enumerate(results):
                doc_id = get_id(doc)

                if doc_id not in doc_map:
                    doc_map[doc_id] = doc

                scores[doc_id] = scores.get(doc_id, 0) + 1 / (k + rank + 1)

        add(dense)
        add(sparse)

        ranked_ids = sorted(scores.keys(), key=lambda x: scores[x], reverse=True)

        return [doc_map[doc_id] for doc_id in ranked_ids[:top_k]]

        
    async def asearch_regulations(self, query: str):
        
        async with self._get_semaphore():
            logger.info("[RegulationSearch] Hybrid search (no rerank)")
            try:
                dense_results = await self.retriever.ainvoke(query)
                logger.info("[RegulationSearch] Dense results: %d docs", len(dense_results))

                if not dense_results:
                    return []

                bm25 = BM25Retriever.from_documents(dense_results)
                bm25.k = 10

                sparse_results = await asyncio.to_thread(bm25.invoke, query)
                logger.info("[RegulationSearch] Sparse (BM25) results: %d docs", len(sparse_results))

                hybrid_results = self._merge_results(dense_results, sparse_results)
                logger.info("[RegulationSearch] RRF top results: %d docs — returning top 3", len(hybrid_results))

                return hybrid_results[:3]

            except (psycopg.OperationalError, Exception) as e:
                if isinstance(e, psycopg.OperationalError):
                    logger.warning("[RegulationSearch] Stale DB connection — %s", e)
                    raise
                logger.error("[RegulationSearch] Search failed: %s", str(e), exc_info=True)
                raise
    

# Lazy singleton — created on first use so ASYNC_DB_URL is not required at import time.
_regulation_engine = None
_regulation_vector_service = None
_regulation_lock = threading.Lock()


def _get_async_db_url() -> str:
    """Derive the async DB URL from DATABASE_URL at runtime."""
    raw = os.environ.get("ASYNC_DB_URL") or os.environ.get("DATABASE_URL", "")
    # Convert sync schemes to asyncpg scheme
    raw = raw.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    raw = raw.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw


def _get_regulation_vector_service() -> "RegulationVectorService":
    """Return the cached RegulationVectorService, creating it on first call."""
    global _regulation_engine, _regulation_vector_service
    if _regulation_vector_service is None:
        with _regulation_lock:
            if _regulation_vector_service is None:
                _regulation_engine = create_async_engine(
                    _get_async_db_url(),
                    pool_pre_ping=True,
                    pool_recycle=300,
                )
                _regulation_vector_service = RegulationVectorService(
                    regulation_connection=_regulation_engine
                )
    return _regulation_vector_service


# Backwards-compatible alias — accesses via property-style helper
regulation_vector_service = None  # Will be initialised lazily on first access

_vs_cache: OrderedDict[str, VectorService] = OrderedDict()
_vs_lock = threading.Lock()
_VS_MAXSIZE = 32


def get_vector_service(tenant_db_name: str) -> VectorService:
    with _vs_lock:
        if tenant_db_name in _vs_cache:
            _vs_cache.move_to_end(tenant_db_name)
            return _vs_cache[tenant_db_name]

    logger.info("[VectorService] Creating new VectorService for tenant=%s", tenant_db_name)
    url = _build_tenant_db_url(tenant_db_name)
    tenant_engine = create_engine(url, pool_pre_ping=True, pool_recycle=300)
    instance = VectorService(tenant_connection=tenant_engine)

    with _vs_lock:
        if tenant_db_name in _vs_cache:
            _vs_cache.move_to_end(tenant_db_name)
            return _vs_cache[tenant_db_name]

        if len(_vs_cache) >= _VS_MAXSIZE:
            _vs_cache.popitem(last=False)

        _vs_cache[tenant_db_name] = instance
        logger.info("[VectorService] Cached VectorService for tenant=%s (cache size=%d)", tenant_db_name, len(_vs_cache))

    return instance


def invalidate_vector_service(tenant_db_name: str) -> None:
    """Remove a stale VectorService from cache so the next call creates a fresh one."""
    with _vs_lock:
        removed = _vs_cache.pop(tenant_db_name, None)
        if removed:
            logger.info("[VectorService] Invalidated cache for tenant=%s", tenant_db_name)
        else:
            logger.info("[VectorService] invalidate_vector_service called but tenant=%s was not in cache", tenant_db_name)
