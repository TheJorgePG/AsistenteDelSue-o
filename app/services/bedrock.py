import json
from dataclasses import dataclass
from typing import Any, Protocol

import boto3
from botocore.config import Config

from app.models.vector import VECTOR_DIMENSIONS


class BedrockRuntimeClient(Protocol):
    def invoke_model(
        self,
        *,
        modelId: str,
        body: str,
        accept: str,
        contentType: str,
    ) -> dict[str, Any]: ...

    def converse(
        self,
        *,
        modelId: str,
        messages: list[dict[str, Any]],
        inferenceConfig: dict[str, Any],
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class GeneratedContent:
    text: str


class BedrockModel:
    def __init__(
        self,
        generation_model: str,
        embedding_model: str,
        aws_region: str | None = None,
        client: BedrockRuntimeClient | None = None,
    ):
        self._client = (
            client
            if client is not None
            else boto3.client(
                "bedrock-runtime",
                region_name=aws_region,
                config=Config(
                    connect_timeout=5,
                    read_timeout=120,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
        )
        self._generation_model = generation_model
        self._embedding_model = embedding_model

    @property
    def index_version(self) -> str:
        return (
            f"{self._embedding_model}:{VECTOR_DIMENSIONS}:"
            "titan-v2-shared-text-v1"
        )

    def generate_content(self, prompt: str) -> GeneratedContent:
        response = self._client.converse(
            modelId=self._generation_model,
            messages=[
                {"role": "user", "content": [{"text": prompt}]},
            ],
            inferenceConfig={"maxTokens": 512, "temperature": 0.2},
        )
        message = response.get("output", {}).get("message", {})
        content = message.get("content", [])
        answer = "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ).strip()
        if not answer:
            raise RuntimeError("Amazon Bedrock devolvió una respuesta vacía")
        return GeneratedContent(text=answer)

    def embed_document(self, content: str) -> list[float]:
        return self._embed(content)

    def embed_query(self, query: str) -> list[float]:
        return self._embed(query)

    def _embed(self, content: str) -> list[float]:
        response = self._client.invoke_model(
            modelId=self._embedding_model,
            body=json.dumps({
                "inputText": content,
                "dimensions": VECTOR_DIMENSIONS,
                "normalize": True,
            }),
            accept="application/json",
            contentType="application/json",
        )
        result = json.loads(response["body"].read())
        embedding = result.get("embedding")
        if not isinstance(embedding, list) or not embedding:
            raise RuntimeError("Amazon Bedrock no devolvió un embedding")
        vector = [float(value) for value in embedding]
        if len(vector) != VECTOR_DIMENSIONS:
            raise ValueError(
                f"El embedding tiene {len(vector)} dimensiones; "
                f"se esperaban {VECTOR_DIMENSIONS}"
            )
        return vector
