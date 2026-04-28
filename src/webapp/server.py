from __future__ import annotations

import json
import mimetypes
import socket
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from src.domain.models import AppConfig
from src.utils.logger import configure_logging
from src.webapp import dialogs
from src.webapp.state import WebAppState


def _resolve_static_dir(resource_root: Path) -> Path:
    candidates = (
        resource_root / "src" / "webapp" / "static",
        resource_root / "webapp" / "static",
        resource_root / "static",
        Path(sys.executable).resolve().parent / "_internal" / "src" / "webapp" / "static",
        Path(__file__).resolve().parent / "static",
    )
    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate
    raise RuntimeError("未找到 Web 前端静态资源目录。")


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class WebApplication:
    def __init__(self, resource_root: Path, work_root: Path) -> None:
        config = AppConfig.build(resource_root, work_root)
        logger = configure_logging(config.logs_dir)
        self.state = WebAppState(config, logger)
        self.static_dir = _resolve_static_dir(resource_root)
        self.port = _pick_free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), self._build_handler())

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def _build_handler(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/" or path == "/index.html":
                    return self._serve_file(app.static_dir / "index.html", content_type="text/html; charset=utf-8")
                if path.startswith("/static/"):
                    return self._serve_static(path.removeprefix("/static/"))
                if path == "/api/state":
                    return self._write_json(app.state.snapshot())
                if path.startswith("/api/overview/"):
                    mode = path.rsplit("/", 1)[-1]
                    return self._call_json(lambda: app.state.overview_payload(mode))
                if path.startswith("/api/waveform/"):
                    task_id = path.rsplit("/", 1)[-1]
                    mode = parse_qs(parsed.query).get("mode", ["source"])[0]
                    return self._call_json(lambda: app.state.waveform_payload(task_id, mode))
                if path.startswith("/api/audio/"):
                    task_id = path.rsplit("/", 1)[-1]
                    mode = parse_qs(parsed.query).get("mode", ["source"])[0]
                    return self._serve_audio(task_id, mode)
                if path == "/api/trim-samples/status":
                    return self._call_json(lambda: app.state.trim_sample_status(load_profile=False))
                if path == "/api/trim-samples/list":
                    return self._call_json(app.state.list_trim_samples)
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                body = self._read_json_body()

                routes = {
                    "/api/dialog/import-files": self._import_files_dialog,
                    "/api/dialog/import-folder": self._import_folder_dialog,
                    "/api/dialog/select-output-dir": self._select_output_dir_dialog,
                    "/api/dialog/select-excel-source": self._select_excel_source_dialog,
                    "/api/output/open": self._open_output_dir,
                    "/api/app/exit": self._exit_application,
                    "/api/excel/paths": lambda: app.state.set_excel_paths(
                        source_path=body.get("source_path"),
                        qa_template_key=body.get("qa_template_key"),
                    ),
                    "/api/excel/process": app.state.start_excel_mapping,
                    "/api/settings/output-dir": lambda: app.state.set_output_dir(str(body.get("path", ""))),
                    "/api/settings/trim-margins": lambda: app.state.set_trim_margins(
                        int(body.get("lead_ms", app.state.config.trim_lead_ms)),
                        int(body.get("tail_ms", app.state.config.trim_tail_ms)),
                        body.get("detection_mode"),
                        body.get("trim_model_precision"),
                        body.get("trim_sample_guided_enabled"),
                    ),
                    "/api/settings/silence-padding": lambda: app.state.set_silence_padding(
                        int(body.get("lead_ms", app.state.config.silence_lead_ms)),
                        int(body.get("tail_ms", app.state.config.silence_tail_ms)),
                        int(body.get("insert_ms", app.state.config.silence_insert_ms)),
                    ),
                    "/api/tasks/remove": lambda: app.state.remove_tasks([str(item) for item in body.get("task_ids", [])]),
                    "/api/tasks/clear": app.state.clear_all_tasks,
                    "/api/process": lambda: app.state.start_processing(
                        str(body.get("action", "")),
                        [str(item) for item in body.get("task_ids", [])],
                    ),
                    "/api/process/retry-failed": app.state.retry_failed,
                    "/api/export": lambda: self._export_results(body),
                    "/api/noise-profile": lambda: app.state.extract_noise_profile(
                        str(body.get("task_id", "")),
                        int(body.get("start_ms", 0)),
                        int(body.get("end_ms", 0)),
                    ),
                    "/api/noise-reduce/current": lambda: app.state.start_noise_reduction_current(
                        str(body.get("task_id", "")),
                        int(body.get("start_ms", 0)),
                        int(body.get("end_ms", 0)),
                    ),
                    "/api/noise-reduce/smart-current": lambda: app.state.start_smart_noise_reduction_current(
                        str(body.get("task_id", ""))
                    ),
                    "/api/noise-reduce/batch": lambda: app.state.start_noise_reduction_batch(
                        [str(item) for item in body.get("task_ids", [])]
                    ),
                    "/api/noise-reduce/smart-batch": lambda: app.state.start_smart_noise_reduction_batch(
                        [str(item) for item in body.get("task_ids", [])]
                    ),
                    "/api/gain/current": lambda: app.state.start_gain_current(
                        str(body.get("task_id", "")),
                        dict(body.get("options", {})),
                    ),
                    "/api/gain/batch": lambda: app.state.start_gain_batch(
                        [str(item) for item in body.get("task_ids", [])],
                        dict(body.get("options", {})),
                    ),
                    "/api/trim/current": lambda: app.state.apply_manual_trim(
                        str(body.get("task_id", "")),
                        int(body.get("start_ms", 0)),
                        int(body.get("end_ms", 0)),
                    ),
                    "/api/trim-label/current": lambda: app.state.save_current_trim_label(
                        str(body.get("task_id", "")),
                        int(body.get("start_ms", 0)),
                        int(body.get("end_ms", 0)),
                        label_source=str(body.get("label_source", "manual_confirmed")),
                        note=str(body.get("note", "")),
                        mode=str(body.get("mode", "")),
                    ),
                    "/api/trim-label/no-speech": lambda: app.state.save_no_speech_trim_label(
                        str(body.get("task_id", "")),
                        label_source=str(body.get("label_source", "manual_confirmed")),
                        note=str(body.get("note", "")),
                        mode=str(body.get("mode", "")),
                    ),
                    "/api/trim-samples/reload": app.state.reload_trim_samples,
                    "/api/trim-samples/remove": lambda: app.state.remove_trim_samples(
                        [str(item) for item in body.get("sample_ids", [])]
                    ),
                    "/api/silence/current": lambda: app.state.apply_silence_padding(
                        str(body.get("task_id", "")),
                        int(body.get("before_ms", 0)),
                        int(body.get("after_ms", 0)),
                    ),
                    "/api/silence/insert-current": lambda: app.state.apply_insert_silence(
                        str(body.get("task_id", "")),
                        int(body.get("position_ms", 0)),
                        int(body.get("duration_ms", 0)),
                    ),
                    "/api/delete-segment/current": lambda: app.state.apply_delete_segment(
                        str(body.get("task_id", "")),
                        int(body.get("start_ms", 0)),
                        int(body.get("end_ms", 0)),
                    ),
                    "/api/trim/batch": lambda: app.state.start_manual_trim_batch(list(body.get("items", []))),
                    "/api/trim/preview-smart-clear": app.state.clear_smart_trim_preview,
                    "/api/trim/preview-smart-batch": lambda: app.state.preview_smart_trim_batch(
                        [str(item) for item in body.get("task_ids", [])],
                        replace_existing=bool(body.get("replace_existing", True)),
                    ),
                }
                handler = routes.get(path)
                if handler is None:
                    self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                    return
                return self._call_json(handler)

            def _import_files_dialog(self):
                files = dialogs.ask_open_files()
                if files:
                    app.state.start_scan(files)
                return {"selected_count": len(files), "paths": files}

            def _import_folder_dialog(self):
                directory = dialogs.ask_directory(title="选择音频文件夹")
                if directory:
                    app.state.start_scan([directory])
                return {"selected_count": 1 if directory else 0, "path": directory}

            def _select_output_dir_dialog(self):
                directory = dialogs.ask_directory(
                    title="选择输出目录",
                    initial_dir=str(app.state.config.output_dir),
                )
                if directory:
                    directory = app.state.set_output_dir(directory)
                return {"path": directory}

            def _select_excel_source_dialog(self):
                selected = dialogs.ask_open_excel_file(
                    title="选择源话术 Excel",
                    initial_dir=str(Path(app.state.excel_source_path).parent)
                    if app.state.excel_source_path
                    else str(app.state.config.project_root),
                )
                if selected:
                    app.state.set_excel_paths(source_path=selected)
                return {"path": selected}

            def _open_output_dir(self):
                app.state.open_output_dir()
                return {"ok": True}

            def _exit_application(self):
                def shutdown_server() -> None:
                    time.sleep(0.2)
                    app.server.shutdown()

                threading.Thread(target=shutdown_server, name="webapp-shutdown", daemon=True).start()
                return {"closing": True}

            def _export_results(self, body: dict):
                if not app.state.snapshot().get("tasks"):
                    raise RuntimeError("当前没有可导出的结果。")
                target_path = str(body.get("path", "")).strip()
                if not target_path:
                    target_path = dialogs.ask_save_report(app.state.default_export_path())
                if not target_path:
                    return {"saved": False}
                saved_path = app.state.export_results(Path(target_path))
                return {"saved": True, "path": str(saved_path)}

            def _serve_static(self, relative_path: str) -> None:
                safe_path = (app.static_dir / relative_path).resolve()
                if not str(safe_path).startswith(str(app.static_dir.resolve())) or not safe_path.exists():
                    self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                    return
                mime_type, _ = mimetypes.guess_type(str(safe_path))
                self._serve_file(safe_path, content_type=mime_type or "application/octet-stream")

            def _serve_audio(self, task_id: str, mode: str) -> None:
                file_path, suffix = app.state.audio_preview_path(task_id, mode)
                mime_type = "audio/wav" if suffix == ".wav" else (mimetypes.guess_type(str(file_path))[0] or "application/octet-stream")
                self._serve_audio_file(file_path, content_type=mime_type, cache_control="no-store")

            def _serve_audio_file(
                self,
                file_path: Path,
                *,
                content_type: str,
                cache_control: str = "no-store",
            ) -> None:
                file_size = file_path.stat().st_size
                range_header = self.headers.get("Range", "").strip()
                start = 0
                end = max(0, file_size - 1)
                status = HTTPStatus.OK
                content_range_header = ""

                if range_header.startswith("bytes="):
                    range_spec = range_header.split("=", 1)[1].strip()
                    if "," in range_spec:
                        range_spec = range_spec.split(",", 1)[0].strip()
                    start_text, end_text = (range_spec.split("-", 1) + [""])[:2]
                    try:
                        if start_text == "":
                            suffix_len = int(end_text)
                            if suffix_len > 0:
                                start = max(0, file_size - suffix_len)
                        else:
                            start = int(start_text)
                            if end_text != "":
                                end = int(end_text)
                        start = max(0, min(start, max(0, file_size - 1)))
                        end = max(start, min(end, max(0, file_size - 1)))
                        status = HTTPStatus.PARTIAL_CONTENT
                        content_range_header = f"bytes {start}-{end}/{file_size}"
                    except ValueError:
                        start = 0
                        end = max(0, file_size - 1)
                        status = HTTPStatus.OK
                        content_range_header = ""

                chunk_size = max(0, end - start + 1)
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(chunk_size))
                self.send_header("Cache-Control", cache_control)
                if content_range_header:
                    self.send_header("Content-Range", content_range_header)
                self.end_headers()

                if chunk_size <= 0:
                    return

                with file_path.open("rb") as stream:
                    stream.seek(start)
                    remaining = chunk_size
                    while remaining > 0:
                        block = stream.read(min(64 * 1024, remaining))
                        if not block:
                            break
                        self.wfile.write(block)
                        remaining -= len(block)

            def _serve_file(
                self,
                file_path: Path,
                *,
                content_type: str,
                cache_control: str = "no-cache",
            ) -> None:
                content = file_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", cache_control)
                self.end_headers()
                self.wfile.write(content)

            def _read_json_body(self) -> dict:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))

            def _call_json(self, callback):
                try:
                    result = callback()
                except Exception as exc:
                    return self._write_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return self._write_json({"ok": True, "data": result})

            def _write_json(self, payload: dict, *, status: HTTPStatus = HTTPStatus.OK) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

        return Handler

    def run(self) -> int:
        print(f"音频处理 Web 服务已启动：{self.url}")
        webbrowser.open(self.url)
        try:
            self.server.serve_forever(poll_interval=0.3)
        except KeyboardInterrupt:
            pass
        finally:
            self.server.server_close()
        return 0


def run_web_application(resource_root: Path, work_root: Path) -> int:
    app = WebApplication(resource_root, work_root)
    return app.run()
