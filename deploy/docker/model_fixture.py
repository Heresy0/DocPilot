"""Local deterministic test service. This is a protocol fixture, not a language model."""

import hashlib
import json
import math
import re
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock


DIMENSION = 1024
COUNTS = Counter(embeddings=0, rerank=0, summary=0)
LOCK = Lock()
CLAUSE = re.compile(r"付款|支付|结算")


def vector(text):
    normalized = "".join(letter for letter in text.casefold() if letter.isalnum())
    counts = Counter(letter for letter in normalized)
    counts.update(left + right for left, right in zip(normalized, normalized[1:]))
    coordinates = [0.0] * DIMENSION
    for feature, frequency in counts.items():
        index = int.from_bytes(hashlib.blake2s(feature.encode(), digest_size=4).digest(), "big") % DIMENSION
        coordinates[index] += frequency
    if not counts:
        coordinates[0] = 1.0
    magnitude = math.sqrt(sum(coordinate * coordinate for coordinate in coordinates))
    return [coordinate / magnitude for coordinate in coordinates]


def embeddings(payload):
    texts = payload["input"]
    if isinstance(texts, str):
        texts = [texts]
    if (not isinstance(texts, list) or not texts or not all(isinstance(text, str) for text in texts)
            or payload.get("dimensions", DIMENSION) != DIMENSION):
        raise ValueError("Unexpected embedding request")
    return {"object": "list", "model": payload["model"], "data": [
        {"object": "embedding", "index": index, "embedding": vector(text)} for index, text in enumerate(texts)
    ], "usage": {"prompt_tokens": 0, "total_tokens": 0}}


def rerank(payload):
    query = vector(payload["query"])
    scores = [sum(a * b for a, b in zip(query, vector(document))) for document in payload["documents"]]
    ordered = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    return {"results": [{"index": index, "relevance_score": scores[index]}
                        for index in ordered[:payload["top_n"]]]}


def summary(payload):
    evidence = json.loads(payload["messages"][-1]["content"])["evidence"]
    excerpts = []
    for entry in evidence:
        parts = re.split(r"(?<=[。！？；;])|\n", entry["text"])
        quote = next((part.strip() for part in parts if CLAUSE.search(part) and len(part.strip()) >= 12), None)
        if quote is not None:
            excerpts.append({"chunk_id": entry["chunk_id"], "text": quote})
    return {"id": "contract-fixture", "object": "chat.completion", "created": 0, "model": payload["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps({"excerpts": excerpts}, ensure_ascii=False)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


ROUTES = {"/v1/embeddings": ("embeddings", embeddings), "/rerank": ("rerank", rerank),
          "/v1/chat/completions": ("summary", summary)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send_json(self, status, payload):
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        if self.path != "/counts":
            self.send_json(404, {"error": "Unknown fixture endpoint"})
            return
        with LOCK:
            counts = dict(COUNTS)
        self.send_json(200, counts)

    def do_POST(self):
        route = ROUTES.get(self.path)
        if route is None:
            self.send_json(404, {"error": "Unknown fixture endpoint"})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 512_000:
                raise ValueError("Invalid fixture request size")
            counter, generate = route
            response = generate(json.loads(self.rfile.read(length)))
        except (KeyError, IndexError, TypeError, ValueError):
            self.send_json(400, {"error": "Invalid fixture request"})
            return
        with LOCK:
            COUNTS[counter] += 1
        self.send_json(200, response)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
