"""Synthetic-only tests for F2 embedding memory, near-duplicates, and search."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cli.core.f2_embeddings import (
    cluster_embeddings,
    cosine_similarity,
    fetch_embedding_openai_compatible,
    find_near_duplicates,
    load_embeddings,
    match_known_game,
    save_embedding,
    search_by_vector,
)


class F2EmbeddingsTests(unittest.TestCase):
    def test_store_match_duplicates_and_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "embeddings.sqlite3"
            save_embedding(db, content_sha256="a" * 64, model="emb-v1", vector=(1.0, 0.0, 0.0), game_label="Game Alpha")
            save_embedding(db, content_sha256="b" * 64, model="emb-v1", vector=(0.99, 0.14, 0.0), game_label=None)
            save_embedding(db, content_sha256="c" * 64, model="emb-v1", vector=(0.0, 1.0, 0.0), game_label="Game Beta")

            index = load_embeddings(db, model="emb-v1")
            self.assertEqual(len(index), 3)
            self.assertAlmostEqual(cosine_similarity((1.0, 0.0), (0.0, 1.0)), 0.0, places=5)

            matched = match_known_game((0.98, 0.1, 0.0), index, min_similarity=0.82)
            self.assertIsNotNone(matched)
            self.assertEqual(matched[0], "Game Alpha")

            self.assertIsNone(match_known_game((0.0, 0.0, 1.0), index, min_similarity=0.82))

            dups = find_near_duplicates(index, min_similarity=0.95)
            self.assertEqual(len(dups), 1)
            self.assertEqual({dups[0][0], dups[0][1]}, {"a" * 64, "b" * 64})

            ranked = search_by_vector((0.0, 1.0, 0.0), index, top_k=2)
            self.assertEqual(ranked[0][0], "c" * 64)
            self.assertEqual(ranked[0][2], "Game Beta")

            clusters = cluster_embeddings(index, min_similarity=0.85)
            self.assertEqual([len(c) for c in clusters], [2, 1])
            self.assertEqual({r.content_sha256 for r in clusters[0]}, {"a" * 64, "b" * 64})
            self.assertEqual({r.content_sha256 for r in clusters[1]}, {"c" * 64})

    def test_fetch_embedding_openai_compatible(self):
        fake_resp = MagicMock()
        fake_resp.json.return_value = {"data": [{"embedding": [0.1, 0.2, 0.3]}]}
        fake_resp.raise_for_status.return_value = None
        with patch("cli.core.f2_embeddings.requests.post", return_value=fake_resp) as mock_post:
            vec = fetch_embedding_openai_compatible(
                base_url="http://127.0.0.1:8001/v1",
                model="emb-model",
                input_value="goal celebration",
                api_key="tok",
            )
        self.assertEqual(vec, (0.1, 0.2, 0.3))
        self.assertEqual(mock_post.call_args.args[0], "http://127.0.0.1:8001/v1/embeddings")
        self.assertEqual(mock_post.call_args.kwargs["headers"]["Authorization"], "Bearer tok")


if __name__ == "__main__":
    unittest.main()
