from unittest.mock import MagicMock, patch

from embeddings import embed_text


def test_embed_text_calls_voyage_with_768_dims():
    fake_response = MagicMock()
    fake_response.embeddings = [[0.1] * 768]

    with patch("embeddings._client") as mock_client:
        mock_client.embed.return_value = fake_response
        result = embed_text("felt tired after the ride")

    mock_client.embed.assert_called_once_with(
        texts=["felt tired after the ride"],
        model="voyage-4-lite",
        output_dimension=768,
    )
    assert result == [0.1] * 768
