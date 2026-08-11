import os

import voyageai

_client = voyageai.Client(api_key=os.environ["VOYAGE_API_KEY"])


def embed_text(text: str) -> list[float]:
    """Embed a single string to a 768-dim vector via Voyage AI (voyage-4-lite)."""
    response = _client.embed(
        texts=[text],
        model="voyage-4-lite",
        output_dimension=768,
    )
    return response.embeddings[0]
