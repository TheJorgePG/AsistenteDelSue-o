import hashlib
from typing import Protocol

from sqlalchemy import delete, text
from sqlalchemy.engine import Connection

from app.core.database import SessionLocal, engine
from app.models.vector import VECTOR_DIMENSIONS, SleepGuideChunkModel
from app.services.rag import RetrievedChunk, split_pages


_INDEX_LOCK_KEY = 731942681


class EmbeddingProvider(Protocol):
    @property
    def index_version(self) -> str: ...

    def embed_document(self, content: str) -> list[float]: ...

    def embed_query(self, query: str) -> list[float]: ...


class PgVectorSleepGuideRetriever:
    def __init__(
        self,
        pages: list[str],
        embedder: EmbeddingProvider,
        top_k: int = 2,
    ):
        if top_k < 1:
            raise ValueError("top_k debe ser mayor que cero")
        self.top_k = top_k
        self._chunks = split_pages(pages)
        if not self._chunks:
            raise ValueError("El documento de referencia no contiene texto indexable")
        self._embedder = embedder
        index_source = (
            f"{self._embedder.index_version}:chunker-v1\n" + "\n".join(pages)
        )
        self._source_sha256 = hashlib.sha256(index_source.encode("utf-8")).hexdigest()
        self._ensure_index()

    @property
    def chunk_count(self) -> int:
        return len(self._chunks)

    def _ensure_index(self) -> None:
        with engine.connect() as connection:
            connection.execute(
                text("SELECT pg_advisory_lock(:lock_key)"),
                {"lock_key": _INDEX_LOCK_KEY},
            ).scalar_one()
            connection.commit()
            try:
                self._ensure_vector_table(connection)
                with SessionLocal() as session:
                    existing = (
                        session.query(
                            SleepGuideChunkModel.source_sha256,
                            SleepGuideChunkModel.chunk_index,
                        )
                        .order_by(SleepGuideChunkModel.chunk_index)
                        .all()
                    )
                expected = [
                    (self._source_sha256, index)
                    for index in range(len(self._chunks))
                ]
                if existing == expected:
                    return

                embeddings = [
                    self._embedder.embed_document(chunk.text)
                    for chunk in self._chunks
                ]
                with SessionLocal.begin() as session:
                    session.execute(delete(SleepGuideChunkModel))
                    session.add_all(
                        SleepGuideChunkModel(
                            source_sha256=self._source_sha256,
                            chunk_index=index,
                            page=chunk.page,
                            content=chunk.text,
                            embedding=embedding,
                        )
                        for index, (chunk, embedding) in enumerate(
                            zip(self._chunks, embeddings)
                        )
                    )
            finally:
                connection.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": _INDEX_LOCK_KEY},
                ).scalar_one()
                connection.commit()

    @staticmethod
    def _ensure_vector_table(connection: Connection) -> None:
        existing_type = connection.execute(
            text(
                """
                SELECT format_type(attribute.atttypid, attribute.atttypmod)
                FROM pg_attribute AS attribute
                WHERE attribute.attrelid = to_regclass(:table_name)
                  AND attribute.attname = 'embedding'
                  AND NOT attribute.attisdropped
                """
            ),
            {"table_name": SleepGuideChunkModel.__table__.name},
        ).scalar_one_or_none()
        expected_type = f"vector({VECTOR_DIMENSIONS})"
        if existing_type is not None and existing_type != expected_type:
            SleepGuideChunkModel.__table__.drop(
                bind=connection, checkfirst=True
            )
            connection.commit()
        SleepGuideChunkModel.__table__.create(bind=connection, checkfirst=True)
        connection.commit()

    def retrieve(self, question: str) -> list[RetrievedChunk]:
        embedding = self._embedder.embed_query(question)
        distance = SleepGuideChunkModel.embedding.cosine_distance(embedding)
        with SessionLocal() as session:
            rows = (
                session.query(SleepGuideChunkModel, distance.label("distance"))
                .filter(SleepGuideChunkModel.source_sha256 == self._source_sha256)
                .order_by(distance)
                .limit(self.top_k)
                .all()
            )

        retrieved = []
        for chunk, cosine_distance in rows:
            similarity = max(0.0, 1.0 - float(cosine_distance))
            if similarity > 0:
                retrieved.append(
                    RetrievedChunk(
                        chunk.content,
                        chunk.page,
                        round(similarity * 100, 2),
                    )
                )
        return retrieved
