"""A fake OpenAI files + batches server on ``httpx2.MockTransport``: the real ``AsyncOpenAI`` client talks to
it, so the wire format is exercised without any network. Used by the pipeline and the API tests.

    server = FakeOpenAI()
    client = server.client()            # AsyncOpenAI pointed at the fake
    server.script = ["in_progress", "completed"]   # status after each retrieve
    server.respond = lambda cid, body: (200, completion)   # per request line
"""

import itertools
import json
from collections.abc import Callable
from typing import Any

import httpx2
from openai import AsyncOpenAI

from backend.pipeline.models.llm_responses import PageTable, TableRow

Response = tuple[int, dict[str, Any]] | dict[str, Any]  # (status_code, body) or {"error": {...}} line error


def table_body(n_rows: int = 2, ring: str = "A1", prompt_tokens: int = 1000, completion_tokens: int = 400) -> dict:
    rows = [
        TableRow(
            row_number=i,
            ring_no=f"{ring}{i}",
            species="Tannenmeise" if i == 1 else "ll",  # "ll" is resolved by post-processing
            sex="m",
            age="dj",  # converted to Fd by post-processing
            date="16.7.",
            time="07:30",
            wing_length_mm="62",
            weight_g="9.5",
            additional_remark="",
        )
        for i in range(1, n_rows + 1)
    ]
    table = PageTable(rows=rows, page_confidence=0.9)
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": table.model_dump_json()}}
        ],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": 1400},
    }


class FakeOpenAI:
    def __init__(self, unsupported: bool = False):
        self.unsupported = unsupported
        self.files: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.batches: dict[str, dict[str, Any]] = {}
        self.scripts: dict[str, list[str]] = {}
        self.script: list[str] = ["in_progress", "completed"]
        self.respond: Callable[[str, dict], Response] = lambda cid, body: (200, table_body())
        self.calls: list[str] = []
        self.fail_delete = False
        self.fail_create_batch = False
        self._ids = itertools.count(1)

    def client(self) -> AsyncOpenAI:
        return AsyncOpenAI(
            api_key="test",
            base_url="http://fake-openai/v1",
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle)),
            max_retries=0,
        )

    # ---------- helpers for tests ----------

    def input_lines(self, batch_id: str) -> list[dict]:
        data = self.files[self.batches[batch_id]["input_file_id"]]
        return [json.loads(line) for line in data.splitlines() if line.strip()]

    def set_status(self, batch_id: str, status: str) -> None:
        self.batches[batch_id]["status"] = status
        if status in ("completed", "expired", "failed", "cancelled"):
            self._finish(batch_id)

    # ---------- HTTP ----------

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/v1")
        self.calls.append(f"{request.method} {path}")
        if self.unsupported:
            return httpx2.Response(404, json={"error": {"message": "Not Found", "type": "invalid_request_error"}})
        if request.method == "POST" and path == "/files":
            fid = f"file-{next(self._ids)}"
            self.files[fid] = _multipart_file(request)
            return httpx2.Response(200, json=_file(fid, len(self.files[fid])))
        if request.method == "POST" and path == "/batches":
            if self.fail_create_batch:
                return httpx2.Response(500, json={"error": {"message": "boom"}})
            body = json.loads(request.content)
            bid = f"batch_{next(self._ids)}"
            n = len([x for x in self.files[body["input_file_id"]].splitlines() if x.strip()])
            self.batches[bid] = {
                "id": bid,
                "object": "batch",
                "endpoint": body["endpoint"],
                "completion_window": "24h",
                "created_at": 0,
                "input_file_id": body["input_file_id"],
                "status": "validating",
                "output_file_id": None,
                "error_file_id": None,
                "metadata": body.get("metadata"),
                "request_counts": {"total": n, "completed": 0, "failed": 0},
            }
            self.scripts[bid] = list(self.script)
            return httpx2.Response(200, json=self.batches[bid])
        if request.method == "GET" and path.startswith("/batches/"):
            bid = path.split("/")[2]
            if bid not in self.batches:
                return httpx2.Response(404, json={"error": {"message": "no such batch"}})
            b = self.batches[bid]
            if b["status"] == "cancelling":
                self.set_status(bid, "cancelled")
            elif self.scripts[bid] and b["status"] not in ("completed", "failed", "expired", "cancelled"):
                status = self.scripts[bid].pop(0)
                if status == "in_progress":
                    b["request_counts"]["completed"] = b["request_counts"]["total"] // 2
                if status == "failed":
                    b["errors"] = {
                        "object": "list",
                        "data": [{"code": "invalid", "message": "provider rejected the batch"}],
                    }
                self.set_status(bid, status)
            return httpx2.Response(200, json=b)
        if request.method == "POST" and path.endswith("/cancel"):
            bid = path.split("/")[2]
            self.batches[bid]["status"] = "cancelling"
            return httpx2.Response(200, json=self.batches[bid])
        if request.method == "GET" and path.endswith("/content"):
            fid = path.split("/")[2]
            return httpx2.Response(200, content=self.files[fid])
        if request.method == "DELETE" and path.startswith("/files/"):
            fid = path.split("/")[2]
            if self.fail_delete:
                return httpx2.Response(500, json={"error": {"message": "nope"}})
            self.deleted.append(fid)  # content kept so tests can still inspect it
            return httpx2.Response(200, json={"id": fid, "object": "file", "deleted": True})
        return httpx2.Response(404, json={"error": {"message": f"unexpected {request.method} {path}"}})

    def _finish(self, bid: str) -> None:
        """Write the output/error files for a finished job (expired/failed: nothing was answered)."""
        b = self.batches[bid]
        if b["output_file_id"] or b["error_file_id"] or b["status"] != "completed":
            return
        out, err = [], []
        for line in self.input_lines(bid):
            res = self.respond(line["custom_id"], line["body"])
            if isinstance(res, dict):
                err.append({"id": "r", "custom_id": line["custom_id"], "response": None, **res})
            else:
                status, body = res
                entry = {
                    "id": "r",
                    "custom_id": line["custom_id"],
                    "error": None,
                    "response": {"status_code": status, "request_id": "q", "body": body},
                }
                (out if status == 200 else err).append(entry)
        for name, lines in (("output_file_id", out), ("error_file_id", err)):
            if lines:
                fid = f"file-{next(self._ids)}"
                self.files[fid] = "".join(json.dumps(x) + "\n" for x in lines).encode()
                b[name] = fid
        b["request_counts"] = {"total": len(out) + len(err), "completed": len(out), "failed": len(err)}


def _file(fid: str, size: int) -> dict:
    return {
        "id": fid,
        "object": "file",
        "bytes": size,
        "created_at": 0,
        "filename": "in.jsonl",
        "purpose": "batch",
        "status": "processed",
    }


def _multipart_file(request: httpx2.Request) -> bytes:
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    for part in request.content.split(b"--" + boundary):
        if b'name="file"' in part:
            return part.split(b"\r\n\r\n", 1)[1].removesuffix(b"\r\n")
    raise AssertionError("no file part in upload")
