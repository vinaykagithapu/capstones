"""Start and stop the Dory2.0 llama-server for one loop count.

The loop count is a *load-time* setting in llama.cpp: it arrives through
`--override-kv dory2.num_loops=int:N` and cannot be changed per request, unlike
the vLLM path where it is a request field. Four loop counts therefore mean four
cold starts, and on 7.7 GB of RAM four servers cannot coexist. This module owns
that lifecycle so the ladder and the router share one implementation.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BIN = Path.home() / "src/llama.cpp-dory/build/bin/llama-server"
DEFAULT_MODEL = Path.home() / "src/models/NVIDIA-Nemotron-Labs-Dory2.0-4B-Q4_K_M.gguf"


def free_port(start: int = 8399) -> int:
    """Find a free TCP port, so a leftover server never silently handles the run."""
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port in range")


def peak_rss_mb(pid: int) -> float:
    """VmHWM in MiB, the kernel's own high-water mark for the process."""
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    return 0.0


@dataclass
class Server:
    base_url: str
    pid: int
    loops: int
    kv_mode: str
    port: int
    log_path: Path
    started_at: float

    def chat(
        self,
        prompt: str,
        max_tokens: int = 128,
        thinking: bool = False,
        seed: int = 0,
        timeout: float = 1800,
    ) -> dict:
        """One chat completion. Returns text, timings and token counts."""
        payload = {
            "model": "dory",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 0,
            "min_p": 0.0,
            "repeat_penalty": 1.0,
            "seed": seed,
            "chat_template_kwargs": {"enable_thinking": thinking},
        }
        body = json.dumps(payload).encode()
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        started = time.perf_counter()
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        wall = time.perf_counter() - started

        choice = data["choices"][0]
        timings = data.get("timings") or {}
        usage = data.get("usage") or {}
        return {
            "text": choice["message"].get("content") or "",
            "finish_reason": choice.get("finish_reason"),
            "prompt_tokens": usage.get("prompt_tokens", timings.get("prompt_n", 0)),
            "completion_tokens": usage.get(
                "completion_tokens", timings.get("predicted_n", 0)
            ),
            "prompt_per_second": timings.get("prompt_per_second"),
            "predicted_per_second": timings.get("predicted_per_second"),
            "wall_s": round(wall, 3),
        }


def build_command(
    *,
    bin_path: Path,
    model_path: Path,
    port: int,
    loops: int,
    kv_mode: str,
    ctx_size: int,
    threads: int,
    slots: int = 1,
) -> list[str]:
    return [
        str(bin_path),
        "-m", str(model_path),
        "--alias", "dory",
        "--host", "127.0.0.1",
        "--port", str(port),
        "-ngl", "0",
        "-t", str(threads),
        "--ctx-size", str(ctx_size),
        "--parallel", str(slots),
        "--batch-size", "256",
        "--ubatch-size", "256",
        "--cache-type-k", "f16",
        "--cache-type-v", "f16",
        "--no-context-shift",
        "--jinja",
        "--metrics",
        "--override-kv",
        f"dory2.num_loops=int:{loops},dory2.recurrent_kv_cache_mode=str:{kv_mode}",
    ]


@contextmanager
def running(
    loops: int,
    kv_mode: str = "per_loop",
    ctx_size: int = 4096,
    threads: int = 2,
    bin_path: Path = DEFAULT_BIN,
    model_path: Path = DEFAULT_MODEL,
    log_dir: Path = Path("results/serve"),
    boot_timeout: float = 600,
):
    """Start a server for one loop count, yield it, then stop it cleanly."""
    log_dir.mkdir(parents=True, exist_ok=True)
    port = free_port()
    log_path = log_dir / f"k{loops}-{kv_mode}.log"
    cmd = build_command(
        bin_path=bin_path,
        model_path=model_path,
        port=port,
        loops=loops,
        kv_mode=kv_mode,
        ctx_size=ctx_size,
        threads=threads,
    )

    started = time.perf_counter()
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)

    base_url = f"http://127.0.0.1:{port}"
    server_rss = 0.0
    try:
        deadline = time.time() + boot_timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                tail = log_path.read_text(errors="replace")[-2000:]
                raise RuntimeError(f"server exited with {proc.returncode}\n{tail}")
            try:
                with urllib.request.urlopen(f"{base_url}/health", timeout=2):
                    break
            except (urllib.error.URLError, ConnectionError, OSError):
                time.sleep(0.5)
        else:
            raise TimeoutError(f"server not healthy after {boot_timeout}s")

        server = Server(
            base_url=base_url,
            pid=proc.pid,
            loops=loops,
            kv_mode=kv_mode,
            port=port,
            log_path=log_path,
            started_at=started,
        )
        yield server
    finally:
        if proc.poll() is None:
            server_rss = peak_rss_mb(proc.pid)
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        if server_rss:
            with open(log_dir / "rss.jsonl", "a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "loops": loops,
                            "kv_mode": kv_mode,
                            "ctx_size": ctx_size,
                            "peak_rss_mb": round(server_rss, 1),
                        }
                    )
                    + "\n"
                )


def boot_time(server: Server) -> float:
    """Seconds from process spawn to a healthy server (cold start)."""
    return round(time.perf_counter() - server.started_at, 1)


def read_rss(log_dir: Path) -> list[dict]:
    path = Path(log_dir) / "rss.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


if __name__ == "__main__":  # tiny manual probe
    os.environ.setdefault("GGML_LOG_LEVEL", "warn")
    with running(loops=2) as srv:
        out = srv.chat("What is 47 + 68? Answer with the number only.", max_tokens=64)
        print(json.dumps(out, indent=2))
        print("boot_s", boot_time(srv))
