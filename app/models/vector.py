from sqlalchemy import Column, Index, Integer, String, Text, UniqueConstraint
from pgvector.sqlalchemy import Vector

from app.core.database import Base


VECTOR_DIMENSIONS = 1024


class SleepGuideChunkModel(Base):
    __tablename__ = "sleep_guide_chunks"
    __table_args__ = (
        UniqueConstraint(
            "source_sha256", "chunk_index", name="uq_sleep_guide_source_chunk"
        ),
        Index(
            "ix_sleep_guide_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id = Column(Integer, primary_key=True)
    source_sha256 = Column(String(64), nullable=False, index=True)
    chunk_index = Column(Integer, nullable=False)
    page = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding = Column(Vector(VECTOR_DIMENSIONS), nullable=False)
