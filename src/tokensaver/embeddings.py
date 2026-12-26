"""The gateway's one shared embedding encoder (CLAUDE.md: never load a second copy).

Built once in the app lifespan as `Services.encoder`. The live-data classifier uses it now; the
semantic cache and RAG must use the same instance. The model is shared, so encodes are
serialised by a lock and run in a worker thread to keep the event loop free.
"""

import threading
from collections.abc import Sequence

import anyio
import numpy as np

from tokensaver.data.embed import Encoder

# Requests carry a few short texts; CLAUDE.md caps embedding batches at 32.
BATCH_SIZE = 32


class EncoderBusy(TimeoutError):
    """The shared encoder stayed busy for longer than the caller could wait."""


class SharedEncoder:
    def __init__(self, encoder: Encoder, model: str) -> None:
        self.model = model
        self.dim = encoder.dim
        self._encoder = encoder
        self._lock = threading.Lock()

    def encode_blocking(
        self, texts: Sequence[str], wait_s: float | None = None
    ) -> np.ndarray:
        """Normalised float32 vectors, one row per text. Waits at most `wait_s` for the lock."""
        if not self._lock.acquire(timeout=-1 if wait_s is None else wait_s):
            raise EncoderBusy(f"the embedding encoder stayed busy for {wait_s} s")
        try:
            return self._encoder.encode(list(texts))
        finally:
            self._lock.release()

    async def encode(
        self, texts: Sequence[str], wait_s: float | None = None
    ) -> np.ndarray:
        """`encode_blocking` in a worker thread. A cancelled caller stops waiting at once; the
        thread finishes on its own (a running encode cannot be interrupted)."""
        return await anyio.to_thread.run_sync(
            self.encode_blocking, texts, wait_s, abandon_on_cancel=True
        )


def load_encoder(model: str, device: str) -> SharedEncoder:
    """Load `model` with sentence-transformers (CPU fallback with a warning).

    It is not warmed up here: the live-data classifier warms it through the request path
    (`LiveDataClassifier.warm_up`), worker thread and lock included.
    """
    from tokensaver.data.embed import SentenceTransformerEncoder

    return SharedEncoder(SentenceTransformerEncoder(model, device, BATCH_SIZE), model)
