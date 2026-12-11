import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from tags_machine_core import execution
from tags_machine_core.clients import gateway_novelai
from tags_machine_core.contracts import FixedRetryPolicy, RenderRequest
from tests.test_execution import _app_config, _png_bytes_with_text


@pytest.fixture(autouse=True)
def reset_throttle():
    execution.reset_novelai_throttle_state()
    yield
    execution.reset_novelai_throttle_state()


@pytest.mark.parametrize("executor", ["core_novelai_client", "ai_image_gateway_raw"])
def test_fixed_retry_http_sends_once_per_attempt(tmp_path, monkeypatch, executor):
    clock = [100.0]
    sends = []
    events = []
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("image.png", _png_bytes_with_text({}))

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sends.append((clock[0], payload))
            status = [429, 503, 200, 200][len(sends) - 1]
            self.send_response(status)
            if status == 429:
                self.send_header("Retry-After", "34")
            self.end_headers()
            self.wfile.write(archive.getvalue() if status == 200 else b"retry after 34s")

        def log_message(self, *args):
            pass

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(execution, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(execution.random, "uniform", lambda *args: 3.0)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    config = _app_config(tmp_path)
    config.generation.executor = executor
    config.novelai.access_token = "local-test-token"
    config.novelai.retry = 3
    # The core client's retrying adapter is HTTPS-only. Inspect the actual client as well
    # as the POSTs to our plain HTTP test server.
    original_factory = execution._novelai_executor_client
    transport_attempts = []

    def make_client(*args, **kwargs):
        client = original_factory(*args, **kwargs)
        transport_attempts.append(client.retry)
        return client

    monkeypatch.setattr(execution, "_novelai_executor_client", make_client)
    policy = FixedRetryPolicy(mode="fixed", interval_seconds=15, max_attempts=3)
    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as server:
        config.novelai.base_url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = RenderRequest(backend="novelai", prompt="test")
            result = execution.execute_render_request(
                config, request, output_dir=tmp_path, image_format="png",
                retry_policy=policy, on_progress=lambda event, data: events.append((event, data)),
            )
            assert len(result.images) == 1
            assert [stamp for stamp, _ in sends] == [100, 115, 130]
            assert sends[0][1] == sends[1][1] == sends[2][1]
            assert sends[0][1]["parameters"]["seed"] >= 0
            assert [data["next_retry_at"] for event, data in events if event == "retry_wait"] == [115, 130]
            assert execution._novelai_cooldown_until == 137
            execution.execute_render_request(config, request, output_dir=tmp_path, image_format="png")
            assert sends[-1][0] == 137
            assert transport_attempts == [1, 3]
        finally:
            server.shutdown()
            thread.join()
            if executor == "ai_image_gateway_raw":
                gateway_novelai._TRANSPORT.close()


def test_split_retry_budget_and_save_boundary(tmp_path, monkeypatch):
    config = _app_config(tmp_path)
    config.novelai.access_token = "test"
    request = RenderRequest(backend="novelai", prompt="test", seed=42, params={"n_samples": 2})
    seeds = []
    outcomes = iter([b"bad image", _png_bytes_with_text({}), RuntimeError("HTTP 401"), RuntimeError("HTTP 401")])

    def send(self, sample):
        seeds.append(sample.seed)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return [SimpleNamespace(filename="image.png", content=outcome)]

    monkeypatch.setattr(execution.NovelAIClient, "generate_images", send)
    monkeypatch.setattr(execution, "_wait_novelai_delay", lambda *args: None)
    policy = FixedRetryPolicy(mode="fixed", interval_seconds=2, max_attempts=2)
    with pytest.raises(RuntimeError, match="401"):
        execution.execute_render_request(config, request, output_dir=tmp_path, image_format="png", retry_policy=policy)
    assert seeds == [42, 42, 43, 43]
    assert len(list(tmp_path.glob("*.png"))) == 1

    outcomes = iter([_png_bytes_with_text({})])
    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(execution, "save_generated_images", disk_full)
    monkeypatch.setattr(execution.tempfile, "tempdir", str(tmp_path))
    with pytest.raises(OSError, match="disk full"):
        execution.execute_render_request(config, request, output_dir=tmp_path, image_format="png", retry_policy=policy)
    assert seeds == [42, 42, 43, 43, 42]
    assert next(tmp_path.glob("novelai-recovery-*/image-1.png")).read_bytes() == _png_bytes_with_text({})


def test_ordinary_job_can_wait_for_cooldown_while_fixed_job_retries(tmp_path, monkeypatch):
    clock = [100.0]
    sent = []
    fixed_waiting = threading.Event()
    ordinary_waiting = threading.Event()
    release_ordinary = threading.Event()
    config = _app_config(tmp_path)
    config.novelai.access_token = "test"

    def send(self, request):
        sent.append((request.prompt, clock[0]))
        if len(sent) == 1:
            raise RuntimeError("HTTP 429 retry after 63s")
        return [SimpleNamespace(filename="image.png", content=_png_bytes_with_text({}))]

    def wait(seconds, cancel_event):
        if seconds == 5:
            fixed_waiting.set()
            assert ordinary_waiting.wait(3)
            clock[0] += seconds
        else:
            deadline = clock[0] + seconds
            ordinary_waiting.set()
            assert release_ordinary.wait(3)
            clock[0] = deadline

    monkeypatch.setattr(execution, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    monkeypatch.setattr(execution.random, "uniform", lambda *args: 2)
    monkeypatch.setattr(execution, "_wait_novelai_delay", wait)
    monkeypatch.setattr(execution.NovelAIClient, "generate_images", send)
    with ThreadPoolExecutor(max_workers=2) as pool:
        def submit(prompt, policy=None):
            return pool.submit(
                execution.execute_render_request, config, RenderRequest(backend="novelai", prompt=prompt),
                retry_policy=policy, output_dir=tmp_path, image_format="png",
            )

        fixed = submit("fixed", FixedRetryPolicy(mode="fixed", interval_seconds=5))
        assert fixed_waiting.wait(3)
        ordinary = submit("ordinary")
        try:
            fixed.result(timeout=3)
            assert not ordinary.done()
        finally:
            release_ordinary.set()
        ordinary.result(timeout=3)
    assert sent == [("fixed", 100), ("fixed", 105), ("ordinary", 165)]
