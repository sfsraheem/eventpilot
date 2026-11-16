"""Embedders. The API depends on the Embedder protocol, so tests can swap in a fake
and never call OpenAI."""

from typing import Protocol

from openai import OpenAI, OpenAIError

EMBEDDING_DIMS = 1536  # text-embedding-3-small; matches chunks.embedding vector(1536)


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OpenAIEmbedder:
    def __init__(self, api_key: str, model: str = "text-embedding-3-small", batch_size: int = 100) -> None:
        self._client = OpenAI(api_key=api_key)
        self._model = model
        self._batch = batch_size

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        try:
            for i in range(0, len(texts), self._batch):
                response = self._client.embeddings.create(model=self._model, input=texts[i:i + self._batch])
                vectors += [d.embedding for d in sorted(response.data, key=lambda d: d.index)]
        except OpenAIError as exc:
            raise EmbeddingError(f"embedding request failed: {type(exc).__name__}") from exc
        if any(len(v) != EMBEDDING_DIMS for v in vectors):
            raise EmbeddingError(f"model {self._model} did not return {EMBEDDING_DIMS}-dim vectors")
        return vectors
