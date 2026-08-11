import os

import voyageai

_client = voyageai.Client(api_key=os.environ["VOYAGE_API_KEY"])


def embed_text(text: str) -> list[float]:
    """Embed a single string to a 1024-dim vector via Voyage AI (voyage-4-lite).

    768 was the original design target, but Voyage only accepts
    output_dimension in {256, 512, 1024, 2048} for this model — 1024 is the
    closest supported value, matching entries.embedding VECTOR(1024).
    """
    response = _client.embed(
        texts=[text],
        model="voyage-4-lite",
        output_dimension=1024,
    )
    return response.embeddings[0]
