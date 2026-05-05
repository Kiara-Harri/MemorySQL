"""consolidate — cluster near-duplicate episodic memories into semantic ones."""

from __future__ import annotations

import math
from collections.abc import Callable
from uuid import UUID

import psycopg

from memory.exceptions import MemorySQLError
from memory.types import MemoryType
from memory.workers._shared import _state

_CONSOLIDATION_SIMILARITY_THRESHOLD: float = 0.70


def _cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Return the dot product of two equal-length L2-normalised vectors (= cosine similarity)."""
    return sum(a * b for a, b in zip(v1, v2, strict=True))


def _average_and_normalise(vectors: list[list[float]]) -> list[float]:
    """Element-wise mean of `vectors`, then L2-normalise."""
    if not vectors:
        raise MemorySQLError("Cannot average an empty list of vectors.")

    dim = len(vectors[0])
    mean_vector = [
        sum(vector[index] for vector in vectors) / len(vectors)
        for index in range(dim)
    ]

    norm = math.sqrt(sum(component * component for component in mean_vector))
    if norm == 0.0:
        return mean_vector
    return [component / norm for component in mean_vector]


def _cluster_indices(
    embeddings: list[list[float]],
    threshold: float,
) -> list[list[int]]:
    """Group indices into connected components by pairwise similarity.

    Returns clusters of size >= 2 only. O(m²) per user, not global.
    """
    count = len(embeddings)
    parent = list(range(count))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        root_left = find(left)
        root_right = find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for i in range(count):
        for j in range(i + 1, count):
            if _cosine_similarity(embeddings[i], embeddings[j]) > threshold:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for index in range(count):
        root = find(index)
        groups.setdefault(root, []).append(index)

    return [members for members in groups.values() if len(members) >= 2]


def consolidate(
    user_id: UUID,
    *,
    llm_verify: Callable[[str], bool] | None = None,
) -> list[UUID]:
    """Cluster near-duplicate episodics for `user_id` and write semantic memories.

    Returns the ids of the new semantic memories created. For clusters of
    size >= 3, an optional `llm_verify` callable confirms the cluster
    expresses one underlying claim before the write — clusters that fail
    verification are skipped.
    """
    conn, _ = _state()

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, content, embedding, embedding_model "
                "FROM memories "
                "WHERE user_id = %s AND memory_type = %s",
                (user_id, MemoryType.EPISODIC.value),
            )
            rows = cur.fetchall()
    except psycopg.Error as exc:
        raise MemorySQLError(f"consolidate fetch failed: {exc}") from exc

    if len(rows) < 2:
        return []

    memory_ids: list[UUID] = [row[0] for row in rows]
    contents: list[str] = [row[1] for row in rows]
    embeddings: list[list[float]] = [list(row[2]) for row in rows]
    embedding_models: list[str] = [row[3] for row in rows]

    clusters = _cluster_indices(embeddings, _CONSOLIDATION_SIMILARITY_THRESHOLD)

    new_semantic_ids: list[UUID] = []
    for cluster in clusters:
        cluster_contents = [contents[index] for index in cluster]
        combined_content = "\n".join(cluster_contents)

        if len(cluster) >= 3 and llm_verify is not None:
            if not llm_verify(combined_content):
                continue

        cluster_embeddings = [embeddings[index] for index in cluster]
        averaged_embedding = _average_and_normalise(cluster_embeddings)

        source_ids = [memory_ids[index] for index in cluster]
        source_model = embedding_models[cluster[0]]
        confidence = len(cluster)

        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO memories ("
                    "    user_id, content, memory_type, embedding,"
                    "    embedding_model, confidence, consolidated_from_ids"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (
                        user_id,
                        combined_content,
                        MemoryType.SEMANTIC.value,
                        averaged_embedding,
                        source_model,
                        confidence,
                        source_ids,
                    ),
                )
                inserted = cur.fetchone()
                if inserted is None:
                    raise MemorySQLError("consolidate insert returned no row")
                new_semantic_id: UUID = inserted[0]

                cur.execute(
                    "UPDATE memories SET consolidated_into_id = %s "
                    "WHERE id = ANY(%s)",
                    (new_semantic_id, source_ids),
                )
            conn.commit()
        except psycopg.Error as exc:
            conn.rollback()
            raise MemorySQLError(f"consolidate write failed: {exc}") from exc

        new_semantic_ids.append(new_semantic_id)

    return new_semantic_ids
