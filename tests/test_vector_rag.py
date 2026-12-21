import json
from io import BytesIO

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from app.models.vector import VECTOR_DIMENSIONS, SleepGuideChunkModel
from app.services.bedrock import BedrockModel
from app.services.vector_rag import PgVectorSleepGuideRetriever


class BedrockStub:
    def __init__(self, embedding):
        self.embedding = embedding
        self.invocations = []
        self.converse_request = None

    def invoke_model(self, *, modelId, body, accept, contentType):
        self.invocations.append({
            "modelId": modelId,
            "body": json.loads(body),
            "accept": accept,
            "contentType": contentType,
        })
        return {
            "body": BytesIO(
                json.dumps({"embedding": self.embedding}).encode("utf-8")
            )
        }

    def converse(self, *, modelId, messages, inferenceConfig):
        self.converse_request = {
            "modelId": modelId,
            "messages": messages,
            "inferenceConfig": inferenceConfig,
        }
        return {
            "output": {
                "message": {
                    "content": [{"text": "Respuesta de prueba"}],
                }
            }
        }


def test_bedrock_embeddings_and_generation_use_configured_models():
    client = BedrockStub([0.1] * VECTOR_DIMENSIONS)
    model = BedrockModel(
        "generation-model",
        "embedding-model",
        aws_region="eu-west-1",
        client=client,
    )

    document_embedding = model.embed_document("contenido de prueba")
    query_embedding = model.embed_query("pregunta de prueba")
    response = model.generate_content("prompt de prueba")

    assert len(document_embedding) == VECTOR_DIMENSIONS
    assert len(query_embedding) == VECTOR_DIMENSIONS
    assert [call["body"]["inputText"] for call in client.invocations] == [
        "contenido de prueba",
        "pregunta de prueba",
    ]
    assert all(
        call["body"] == {
            "inputText": text,
            "dimensions": VECTOR_DIMENSIONS,
            "normalize": True,
        }
        for call, text in zip(
            client.invocations,
            ("contenido de prueba", "pregunta de prueba"),
        )
    )
    assert model.index_version == (
        f"embedding-model:{VECTOR_DIMENSIONS}:titan-v2-shared-text-v1"
    )
    assert client.converse_request is not None
    assert client.converse_request["modelId"] == "generation-model"
    assert client.converse_request["messages"] == [
        {"role": "user", "content": [{"text": "prompt de prueba"}]}
    ]
    assert response.text == "Respuesta de prueba"


def test_bedrock_embedding_rejects_unexpected_dimensions():
    model = BedrockModel(
        "generation-model",
        "embedding-model",
        client=BedrockStub([0.1, 0.2]),
    )

    with pytest.raises(ValueError, match="se esperaban"):
        model.embed_query("pregunta")


def test_bedrock_rejects_empty_generation_response():
    class EmptyConverseStub(BedrockStub):
        def converse(self, *, modelId, messages, inferenceConfig):
            return {"output": {"message": {"content": []}}}

    client = EmptyConverseStub([0.1] * VECTOR_DIMENSIONS)
    model = BedrockModel("generation-model", "embedding-model", client=client)

    with pytest.raises(RuntimeError, match="respuesta vacía"):
        model.generate_content("prompt")


def test_pgvector_retriever_uses_embedder_version_before_indexing(monkeypatch):
    class Embedder:
        index_version = "test-embedding-model"

        def embed_document(self, content):
            return [0.0] * VECTOR_DIMENSIONS

        def embed_query(self, query):
            return [0.0] * VECTOR_DIMENSIONS

    monkeypatch.setattr(
        PgVectorSleepGuideRetriever,
        "_ensure_index",
        lambda self: None,
    )

    retriever = PgVectorSleepGuideRetriever(
        ["Rutina regular para mejorar el descanso."],
        embedder=Embedder(),
    )

    assert retriever.chunk_count == 1


@pytest.mark.parametrize(
    ("existing_type", "expected_actions"),
    [
        ("vector(768)", ["drop", "create"]),
        (f"vector({VECTOR_DIMENSIONS})", ["create"]),
        (None, ["create"]),
    ],
)
def test_vector_table_recreates_only_for_dimension_changes(
    monkeypatch,
    existing_type,
    expected_actions,
):
    class QueryResult:
        def scalar_one_or_none(self):
            return existing_type

    class ConnectionStub:
        commits = 0

        def execute(self, statement, parameters):
            assert parameters["table_name"] == "sleep_guide_chunks"
            return QueryResult()

        def commit(self):
            self.commits += 1

    actions = []
    table_type = type(SleepGuideChunkModel.__table__)
    monkeypatch.setattr(
        table_type,
        "drop",
        lambda self, **kwargs: actions.append("drop"),
    )
    monkeypatch.setattr(
        table_type,
        "create",
        lambda self, **kwargs: actions.append("create"),
    )

    connection = ConnectionStub()
    PgVectorSleepGuideRetriever._ensure_vector_table(connection)

    assert actions == expected_actions


def test_vector_search_uses_cosine_distance_and_hnsw_index():
    distance_query = select(
        SleepGuideChunkModel.embedding.cosine_distance(
            [0.0] * VECTOR_DIMENSIONS
        )
    )
    compiled_query = str(
        distance_query.compile(dialect=postgresql.dialect())
    )
    hnsw_index = next(
        index
        for index in SleepGuideChunkModel.__table__.indexes
        if index.name == "ix_sleep_guide_embedding_hnsw"
    )
    compiled_index = str(
        CreateIndex(hnsw_index).compile(dialect=postgresql.dialect())
    )

    assert "<=>" in compiled_query
    assert "USING hnsw" in compiled_index
    assert "vector_cosine_ops" in compiled_index
