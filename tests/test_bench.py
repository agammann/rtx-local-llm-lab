"""Exercise the CLI against a local HTTP fixture; no model or GPU is required."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import bench

SCRIPT = Path(__file__).resolve().parents[1] / "bench.py"


class BenchmarkTests(unittest.TestCase):
    def run_benchmark(self, resident=False, invalid=None, get_overrides=None, existing=False, overwrite=False, preflight=False):
        calls = []
        model = {"name": "fixture:latest", "digest": "fixture-digest", "size": 123, "size_vram": 0}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                calls.append(self.path)
                if self.path == "/api/version":
                    body = {"version": "fixture"}
                elif self.path == "/api/tags":
                    body = {"models": [model]}
                else:
                    body = {"models": [model] if resident or "/api/generate" in calls else []}
                if get_overrides and self.path in get_overrides:
                    override = get_overrides[self.path]
                    body = override(calls) if callable(override) else override
                self.reply(body)

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append(self.path)
                assert request["stream"] is False
                assert request["options"]["num_ctx"] == 4096
                body = {"done": True, "done_reason": "stop", "response": "fixture response",
                        "total_duration": 2_000_000_000, "load_duration": 1_000_000,
                        "eval_duration": 1_000_000_000, "eval_count": 10}
                if invalid:
                    body.update(invalid(calls) if callable(invalid) else invalid)
                self.reply(body)

            def reply(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as tmp:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                output = Path(tmp) / "result.json"
                if existing:
                    output.write_text('{"previous": true}')
                command = [sys.executable, str(SCRIPT), "--url",
                    f"http://127.0.0.1:{server.server_port}", "--model", model["name"],
                    "--runs", "2", "--output", str(output)]
                if preflight:
                    command.append("--preflight")
                if overwrite:
                    command.append("--overwrite")
                result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                record = json.loads(output.read_text()) if output.exists() else None
                return result, record, calls
            finally:
                server.shutdown()
                worker.join()

    def test_invalid_loaded_context_preserves_output(self):
        for value in (-1, True):
            model = {"name": "fixture:latest", "size_vram": 0, "context_length": value}
            result, record, _ = self.run_benchmark(
                existing=True, overwrite=True, get_overrides={"/api/ps": {"models": [model]}})
            self.assertEqual(result.returncode, 1)
            self.assertEqual(record, {"previous": True})

    def test_preflight_only_reads_metadata(self):
        for overrides, code, message in [
            ({}, 0, "No benchmark run"),
            ({"/api/version": {}}, 1, "Preflight failed"),
            ({"/api/tags": {"models": []}}, 2, "not installed"),
            ({"/api/tags": {"models": [{"name": "fixture:latest", "remote_model": "remote"}]}}, 1, "remote"),
        ]:
            with self.subTest(overrides=overrides):
                result, record, calls = self.run_benchmark(preflight=True, get_overrides=overrides)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(message, result.stdout + result.stderr)
                self.assertIn("Ollama", result.stdout)
                self.assertIn("fixture:latest", result.stdout)
                self.assertEqual(calls, ["/api/version"] if "/api/version" in overrides else ["/api/version", "/api/tags"])
                self.assertIsNone(record)

    def test_resident_model_is_warmup_not_cold(self):
        result, record, calls = self.run_benchmark(resident=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([run["phase"] for run in record["runs"]], ["warmup", "warm", "warm"])
        self.assertTrue(record["initial_model_loaded"])
        self.assertEqual(record["warm_generation_tokens_per_second_mean"], 10)
        self.assertEqual(calls.count("/api/generate"), 3)

    def test_unloaded_model_is_cold_and_cpu_allocation_is_valid(self):
        result, record, _calls = self.run_benchmark()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(record["initial_model_loaded"])
        self.assertEqual(record["runs"][0]["phase"], "cold")
        self.assertEqual(record["loaded_model_vram_bytes"], 0)

    def test_invalid_installed_digest_stops_before_generation(self):
        for metadata in ({}, {"digest": None}, {"digest": "  "}, {"digest": 123}):
            with self.subTest(metadata=metadata):
                model = {"name": "fixture:latest", **metadata}
                result, record, calls = self.run_benchmark(get_overrides={"/api/tags": {"models": [model]}})
                self.assertEqual(result.returncode, 1)
                self.assertIn("valid model digest", result.stderr)
                self.assertIsNone(record)
                self.assertNotIn("/api/generate", calls)

    def test_invalid_installed_digest_preserves_an_existing_output(self):
        result, record, calls = self.run_benchmark(existing=True, overwrite=True,
            get_overrides={"/api/tags": {"models": [{"name": "fixture:latest", "digest": ""}]}})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record, {"previous": True})
        self.assertNotIn("/api/generate", calls)

    def test_old_resident_digest_is_cold_until_the_selected_digest_loads(self):
        def running(calls):
            digest = "fixture-digest" if "/api/generate" in calls else "previous-build"
            return {"models": [{"name": "fixture:latest", "digest": digest, "size_vram": 0}]}
        result, record, _calls = self.run_benchmark(get_overrides={"/api/ps": running})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(record["initial_model_loaded"])
        self.assertEqual(record["runs"][0]["phase"], "cold")
        self.assertEqual(record["model_digest"], "fixture-digest")

    def test_matching_digest_alias_and_omitted_digest_remain_compatible(self):
        for entries in ([{"name": "fixture-alias", "digest": "fixture-digest"}], [{"name": "fixture:latest"}],
                        [{"name": "fixture:latest", "size_vram": 999, "context_length": 999},
                         {"name": "fixture-alias", "digest": "fixture-digest"}]):
            with self.subTest(entries=entries):
                result, record, _calls = self.run_benchmark(get_overrides={"/api/ps": {
                    "models": [{"size_vram": 0, "context_length": 4096, **item} for item in entries]}})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(record["initial_model_loaded"])
                self.assertEqual(record["loaded_context_length"], 4096)
                self.assertEqual(record["loaded_model_vram_bytes"], 0)

    def test_changed_loaded_digest_preserves_an_existing_output(self):
        for digest in ("different-build", None, "", 123):
            with self.subTest(digest=digest):
                def running(calls):
                    return {"models": [{"name": "fixture:latest", "digest": digest, "size_vram": 0}]
                            if "/api/generate" in calls else []}
                result, record, calls = self.run_benchmark(existing=True, overwrite=True,
                    get_overrides={"/api/ps": running})
                self.assertEqual(result.returncode, 1)
                self.assertIn("selected model digest", result.stderr)
                self.assertEqual(record, {"previous": True})
                self.assertEqual(calls.count("/api/generate"), 3)

    def test_generation_model_mismatch_stops_before_saving(self):
        for model, run in [("other:latest", 1), ("fixture:other", 2), ("team/fixture", 1), (None, 1), ([], 1)]:
            with self.subTest(model=model, run=run):
                def reply(calls):
                    return {"model": model if calls.count("/api/generate") == run else "fixture:latest"}
                result, record, calls = self.run_benchmark(invalid=reply, existing=True, overwrite=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("generation model", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(record, {"previous": True})
                self.assertEqual(calls.count("/api/generate"), run)

    def test_generation_accepts_canonical_names_and_same_digest_aliases(self):
        tags = {"models": [{"name": name, "digest": "fixture-digest"}
                           for name in ("fixture:latest", "team/alias:v2")]}
        for model in ("fixture", "registry.ollama.ai/library/fixture:latest", "team/alias:v2"):
            with self.subTest(model=model):
                result, record, _ = self.run_benchmark(invalid={"model": model}, get_overrides={"/api/tags": tags})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(record["model"], "fixture:latest")

    def test_preserves_response_whitespace_and_zero_prompt_tokens(self):
        text = "  indented\n\n"
        result, record, _ = self.run_benchmark(invalid={"response": text, "prompt_eval_count": 0})
        self.assertEqual(result.returncode, 0, result.stderr)
        for run in record["runs"]:
            self.assertEqual(run["response"], text)
            self.assertEqual(run["prompt_tokens"], 0)

    def test_invalid_measurements_fail_without_writing_results(self):
        for invalid in ({"eval_duration": 0}, {"eval_count": None}, {"eval_count": 10**350},
                        {"load_duration": -1},
                        {"prompt_eval_count": -1}, {"prompt_eval_count": False}, {"prompt_eval_count": None}):
            with self.subTest(invalid=invalid):
                result, record, _calls = self.run_benchmark(invalid=invalid)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Benchmark failed:", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIsNone(record)

    def test_existing_output_is_preserved_before_any_model_request(self):
        result, record, calls = self.run_benchmark(existing=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(record, {"previous": True})
        self.assertEqual(calls, [])
        self.assertIn("output already exists", result.stderr)

    def test_explicit_overwrite_requires_complete_valid_measurements(self):
        result, record, _calls = self.run_benchmark(existing=True, overwrite=True, invalid={"done": False})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record, {"previous": True})
        result, record, _calls = self.run_benchmark(existing=True, overwrite=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(record["format"], "rtx-local-llm-lab")
        self.assertEqual(record["request_settings"]["num_ctx"], 4096)

    def test_unavailable_model_and_malformed_metadata_stop_before_generation(self):
        for body, code in [({"models": []}, 2), ({"models": "not a list"}, 1), ({"error": "fixture unavailable"}, 1)]:
            with self.subTest(body=body):
                result, record, calls = self.run_benchmark(get_overrides={"/api/tags": body})
                self.assertEqual(result.returncode, code)
                self.assertIsNone(record)
                self.assertNotIn("/api/generate", calls)
                self.assertNotIn("Traceback", result.stderr)

    def test_unavailable_endpoint_reports_failure_without_result(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server, tempfile.TemporaryDirectory() as tmp:
            port = server.server_port
            server.server_close()
            output = Path(tmp) / "result.json"
            result = subprocess.run([sys.executable, str(SCRIPT), "--url", f"http://127.0.0.1:{port}", "--timeout", "1", "--output", str(output)], capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Benchmark failed", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(output.exists())

            preflight = subprocess.run([sys.executable, str(SCRIPT), "--preflight", "--url",
                f"http://127.0.0.1:{port}", "--timeout", "1"], capture_output=True, text=True, timeout=5)
            self.assertEqual(preflight.returncode, 1)
            self.assertIn("Preflight failed", preflight.stderr)
            self.assertIn("qwen3:1.7b", preflight.stdout)
            self.assertIn("Ollama", preflight.stdout)
            for run in (preflight, result):
                self.assertIn(f"Could not reach Ollama at http://127.0.0.1:{port}", run.stderr)
                self.assertIn("Start Ollama", run.stderr)
                self.assertNotRegex(run.stderr, r"Traceback|urlopen|Errno|WinError|ConnectionRefusedError")
            self.assertFalse(output.exists())

    def test_preflight_rejects_credentials_without_printing_them(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--preflight", "--url",
            "http://user:private-value@localhost:11434"], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn("without credentials", result.stderr)
        self.assertNotIn("private-value", result.stdout + result.stderr)

    def test_remote_models_are_rejected_before_generation(self):
        for field in ['remote_host', 'remote_model']:
            with self.subTest(field=field):
                body = {'models': [{'name': 'fixture:latest', 'digest': 'fixture-digest', field: 'remote-fixture'}]}
                result, record, calls = self.run_benchmark(get_overrides={'/api/tags': body})
                self.assertEqual(result.returncode, 1)
                self.assertIn('selected model is remote', result.stderr)
                self.assertNotIn('/api/generate', calls)
                self.assertIsNone(record)

    def test_api_refuses_redirects_before_contacting_a_second_server(self):
        contacted = []

        class Target(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                contacted.append(self.path)
                body = b'{"version":"fixture"}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

        with ThreadingHTTPServer(('127.0.0.1', 0), Target) as target:
            target_thread = threading.Thread(target=target.serve_forever, daemon=True)
            target_thread.start()
            try:
                class Redirect(BaseHTTPRequestHandler):
                    def log_message(self, *_args):
                        pass

                    def do_GET(self):
                        self.send_response(302)
                        self.send_header('Location', f'http://127.0.0.1:{target.server_port}/api/version')
                        self.end_headers()

                    do_POST = do_GET

                with ThreadingHTTPServer(('127.0.0.1', 0), Redirect) as source:
                    source_thread = threading.Thread(target=source.serve_forever, daemon=True)
                    source_thread.start()
                    try:
                        for payload in (None, {'prompt': 'synthetic'}):
                            with self.subTest(payload=payload):
                                with self.assertRaisesRegex(RuntimeError, 'redirect'):
                                    bench.api_json(f'http://127.0.0.1:{source.server_port}', '/api/version', payload=payload, timeout=2)
                        self.assertEqual(contacted, [])
                    finally:
                        source.shutdown()
                        source_thread.join()
            finally:
                target.shutdown()
                target_thread.join()


if __name__ == "__main__":
    unittest.main()
