import hashlib
import math
from typing import List

def compute_content_hash(text: str) -> str:
    """Computes SHA-256 hash of text to detect unchanged content."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()

def generate_local_embedding(text: str, dims: int = 384) -> List[float]:
    """Generates normalized deterministic 384-dimensional embedding for content.
    In production, this calls a dedicated transformer model.
    """
    cleaned = text.lower().strip()
    vector = [0.0] * dims
    for i, word in enumerate(cleaned.split()):
        word_hash = int(hashlib.md5(word.encode("utf-8")).hexdigest(), 16)
        index = word_hash % dims
        vector[index] += 1.0 / (1.0 + (i * 0.05))

    # Normalize vector to unit length for cosine similarity
    magnitude = math.sqrt(sum(x * x for x in vector))
    if magnitude > 0:
        vector = [x / magnitude for x in vector]
    else:
        vector[0] = 1.0

    return vector

def cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Computes cosine similarity between two unit vectors."""
    return sum(a * b for a, b in zip(vec_a, vec_b))
