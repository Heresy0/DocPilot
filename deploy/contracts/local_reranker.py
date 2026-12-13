"""Serve the frozen multilingual cross-encoder on the private contract network."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from hmac import compare_digest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer


MODEL_NAME = "mmarco-minilm-v2"
MAX_DOCUMENTS = 12
MAX_BODY_BYTES = 128_000
INFERENCE_TIMEOUT = 1.65


class CrossEncoder:
    def __init__(self, model_dir):
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=384)
        pad_id = self.tokenizer.token_to_id("<pad>")
        if pad_id is None:
            raise RuntimeError("Invalid reranker tokenizer")
        self.tokenizer.enable_padding(pad_token="<pad>", pad_id=pad_id)

        options = ort.SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        self.session = ort.InferenceSession(str(model_dir / "model_quint8_avx2.onnx"), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.input_names = {node.name for node in self.session.get_inputs()}
        common = {"input_ids", "attention_mask"}
        if not common <= self.input_names <= common | {"token_type_ids"}:
            raise RuntimeError("Unexpected reranker model inputs")
        self.rank("warmup", ["warmup"], 1, ort.RunOptions())

    def rank(self, query, documents, top_n, run_options):
        pairs = self.tokenizer.encode_batch([(query, document) for document in documents])
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        inputs = {key: np.asarray([getattr(pair, fields[key]) for pair in pairs], dtype=np.int64)
                  for key in self.input_names}
        logits = self.session.run(["logits"], inputs, run_options=run_options)[0].reshape(-1)
        if len(logits) != len(documents) or not np.isfinite(logits).all():
            raise RuntimeError("Invalid reranker scores")
        indices = sorted(range(len(documents)), key=logits.__getitem__, reverse=True)[:top_n]
        scores = 1 / (1 + np.exp(-logits.astype(np.float64).clip(-60, 60)))
        tokens = int(inputs["attention_mask"].sum())
        return {
            "results": [{"index": index, "relevance_score": float(scores[index])} for index in indices],
            "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
        }


class RerankServer(ThreadingHTTPServer):
    def __init__(self, address, encoder, key, model_name):
        self.encoder = encoder
        self.authorization = f"Bearer {key}".encode()
        self.model_name = model_name
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.inference_slot = BoundedSemaphore(1)
        self.connection_slots = BoundedSemaphore(16)
        super().__init__(address, RerankHandler)

    def process_request(self, request, client_address):
        if not self.connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connection_slots.release()


class RerankHandler(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *_args):
        pass

    def send_json(self, status, payload):
        data = json.dumps(payload, allow_nan=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionError, TimeoutError):
            pass

    def do_GET(self):
        if self.path == "/health/ready":
            self.send_json(HTTPStatus.OK, {"status": "ready", "model": self.server.model_name})
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})

    def read_rerank_request(self):
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or "Transfer-Encoding" in self.headers:
            raise ValueError("Unexpected request framing")
        length = int(lengths[0])
        if not 0 < length <= MAX_BODY_BYTES or self.headers.get_content_type() != "application/json":
            raise ValueError("Unexpected request size or type")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Incomplete request")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("model") != self.server.model_name:
            raise ValueError("Unexpected request model")
        query, documents, top_n = payload.get("query"), payload.get("documents"), payload.get("top_n")
        if (not isinstance(query, str) or not query.strip() or len(query) > 600
                or not isinstance(documents, list) or not 1 <= len(documents) <= MAX_DOCUMENTS
                or not all(isinstance(text, str) and text.strip() and len(text) <= 2048 for text in documents)
                or type(top_n) is not int or not 1 <= top_n <= len(documents)):
            raise ValueError("Unexpected rerank request")
        return query, documents, top_n

    def do_POST(self):
        if self.path != "/rerank":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})
            return
        supplied = self.headers.get("Authorization", "").encode("latin-1")
        if not compare_digest(supplied, self.server.authorization):
            self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
            return
        try:
            query, documents, top_n = self.read_rerank_request()
        except (ValueError, TimeoutError, RecursionError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid rerank request"})
            return

        slot = self.server.inference_slot
        if not slot.acquire(blocking=False):
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Reranker busy"})
            return
        options = ort.RunOptions()
        job = self.server.worker.submit(self.server.encoder.rank, query, documents, top_n, options)
        job.add_done_callback(lambda _job: slot.release())
        try:
            response = job.result(timeout=INFERENCE_TIMEOUT)
        except TimeoutError:
            options.terminate = True
            self.send_json(HTTPStatus.GATEWAY_TIMEOUT, {"error": "Rerank timed out"})
        except Exception:
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Rerank failed"})
        else:
            self.send_json(HTTPStatus.OK, response)


def main():
    key = os.environ.get("CONTRACT_RERANK_API_KEY", "").strip()
    if not key or not key.isascii():
        raise RuntimeError("Set a private CONTRACT_RERANK_API_KEY")
    model_name = os.environ.get("CONTRACT_RERANK_MODEL", MODEL_NAME)
    directory = Path(os.environ.get("CONTRACT_LOCAL_RERANK_MODEL_DIR", "/models"))
    with RerankServer(("0.0.0.0", 8080), CrossEncoder(directory), key, model_name) as server:
        with server.worker:
            server.serve_forever()


if __name__ == "__main__":
    main()
