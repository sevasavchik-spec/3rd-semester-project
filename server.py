#!/usr/bin/env python3
"""Локальный интерфейс проверки фото деталей.

Страница открывается в браузере, фото читаются из папки images,
а запрос к Roboflow уходит отсюда — ключ в браузер не попадает.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
IMAGES = ROOT / "images"
PAGE = ROOT / "проверка.html"
ENDPOINT = (
    "https://serverless.roboflow.com/infer/workflows/"
    "seva-savchik-s-workspace/"
    "poisk-treshin-i-skolov-detalej-1793812299942"
)
HOST = "127.0.0.1"
PORT = 8765
ALLOWED = {".jpg", ".jpeg", ".png", ".webp"}
MAX_BODY = 20_000_000
MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def api_key() -> str:
    return os.environ.get("API_KEY", "").strip()


def list_images() -> list[str]:
    if not IMAGES.is_dir():
        return []
    return sorted(
        path.name
        for path in IMAGES.iterdir()
        if path.is_file() and path.suffix.lower() in ALLOWED
    )


def safe_image(name: str) -> Path | None:
    name = unquote(name)
    if not name or name != Path(name).name:
        return None
    path = (IMAGES / name).resolve()
    try:
        path.relative_to(IMAGES.resolve())
    except ValueError:
        return None
    if path.suffix.lower() not in ALLOWED or not path.is_file():
        return None
    return path


def clean_filename(name: str) -> str | None:
    name = Path(unquote(name)).name.strip()
    name = re.sub(r"\s+", " ", name)
    if not name or name in {".", ".."} or Path(name).suffix.lower() not in ALLOWED:
        return None
    if not re.fullmatch(r"[\w.\- ()а-яА-ЯёЁ]+", name):
        return None
    return name


def unique_path(name: str) -> Path:
    candidate = IMAGES / name
    if not candidate.exists():
        return candidate
    stem = Path(name).stem
    suffix = Path(name).suffix
    for index in range(2, 1000):
        candidate = IMAGES / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError("Слишком много файлов с таким именем")


def image_src(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get("value") or value.get("image") or value.get("base64")
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("data:image/") or value.startswith("https://"):
        return value
    return "data:image/jpeg;base64," + value


def public_error(text: str) -> str:
    key = api_key()
    if key:
        text = text.replace(key, "***")
    return text[:500]


def inspect_file(path: Path) -> dict[str, object]:
    key = api_key()
    if not key or key == "YOUR_ROBOFLOW_API_KEY":
        raise RuntimeError("В файле проверить.command не задан API_KEY")

    image64 = base64.b64encode(path.read_bytes()).decode("ascii")
    payload = json.dumps(
        {"inputs": {"image": {"type": "base64", "value": image64}}}
    )
    response = subprocess.run(
        [
            "curl",
            "--silent",
            "--show-error",
            "--max-time",
            "180",
            "-X",
            "POST",
            ENDPOINT,
            "-H",
            "Content-Type: application/json",
            "-H",
            "Authorization: Bearer " + key,
            "--data-binary",
            "@-",
            "-w",
            "\nHTTP_STATUS:%{http_code}",
        ],
        input=payload,
        text=True,
        capture_output=True,
    )
    if response.returncode:
        detail = response.stderr.strip() or "Ошибка соединения"
        raise RuntimeError(public_error(detail))

    raw, separator, status = response.stdout.rpartition("\nHTTP_STATUS:")
    if not separator:
        raise RuntimeError("Не удалось прочитать ответ сервиса")
    if status.strip() != "200":
        raise RuntimeError(public_error(f"HTTP {status.strip()}: {raw[:350]}"))

    data = json.loads(raw)
    output = data.get("outputs")
    if isinstance(output, list):
        output = output[0] if output else None
    if not isinstance(output, dict):
        raise RuntimeError("Workflow не вернул ожидаемый результат")
    if output.get("detection_error"):
        raise RuntimeError("Блок распознавания сообщил об ошибке")

    return {
        "ok": True,
        "name": path.name,
        "inspection_status": output.get("inspection_status", "Статус неизвестен"),
        "defect_count": output.get("defect_count"),
        "crack_count": output.get("crack_count"),
        "image": image_src(output.get("output_image")),
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def do_GET(self) -> None:
        path = unquote(self.path.split("?", 1)[0])
        if path in {"/", "/проверка.html"}:
            self._send_page()
            return
        if path == "/api/images":
            self._send_json({"images": list_images()})
            return
        if path.startswith("/media/"):
            self._send_image(path.removeprefix("/media/"))
            return
        self._send_json({"error": "Не найдено"}, status=404)

    def do_POST(self) -> None:
        path = unquote(self.path.split("?", 1)[0])
        try:
            payload = self._read_json()
        except (ValueError, json.JSONDecodeError):
            self._send_json({"error": "Нужен JSON-запрос"}, status=400)
            return

        if path == "/api/inspect":
            self._inspect(payload)
            return
        if path == "/api/upload":
            self._upload(payload)
            return
        self._send_json({"error": "Не найдено"}, status=404)

    def _inspect(self, payload: object) -> None:
        name = payload.get("name") if isinstance(payload, dict) else None
        if not isinstance(name, str):
            self._send_json({"error": "Укажите имя файла"}, status=400)
            return
        path = safe_image(name)
        if path is None:
            self._send_json({"ok": False, "error": "Файл не найден в папке images"}, status=404)
            return
        try:
            self._send_json(inspect_file(path))
        except (RuntimeError, OSError, json.JSONDecodeError) as exc:
            self._send_json(
                {"ok": False, "name": path.name, "error": public_error(str(exc))}
            )

    def _upload(self, payload: object) -> None:
        if not isinstance(payload, dict):
            self._send_json({"error": "Некорректный запрос"}, status=400)
            return
        name = payload.get("name")
        data = payload.get("data_base64")
        if not isinstance(name, str) or not isinstance(data, str):
            self._send_json({"error": "Нужны имя файла и содержимое"}, status=400)
            return
        clean = clean_filename(name)
        if clean is None:
            self._send_json(
                {"error": "Нужен файл JPG, PNG или WebP с обычным именем"},
                status=400,
            )
            return
        try:
            blob = base64.b64decode(data, validate=True)
        except ValueError:
            self._send_json({"error": "Не удалось прочитать файл"}, status=400)
            return
        if not blob or len(blob) > 15_000_000:
            self._send_json({"error": "Файл пустой или больше 15 МБ"}, status=400)
            return
        IMAGES.mkdir(exist_ok=True)
        destination = unique_path(clean)
        destination.write_bytes(blob)
        self._send_json({"ok": True, "name": destination.name})

    def _read_json(self) -> object:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            raise ValueError("bad length")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _send_page(self) -> None:
        if not PAGE.is_file():
            body = "Не найден файл проверка.html".encode("utf-8")
            self._send(404, "text/plain; charset=utf-8", body)
            return
        self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())

    def _send_image(self, name: str) -> None:
        path = safe_image(name)
        if path is None:
            self._send_json({"error": "Файл не найден"}, status=404)
            return
        self._send(200, MIME[path.suffix.lower()], path.read_bytes())

    def _send_json(self, payload: dict[str, object], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    if not api_key() or api_key() == "YOUR_ROBOFLOW_API_KEY":
        raise SystemExit("Вставьте свой ключ в строку API_KEY файла проверить.command")
    IMAGES.mkdir(exist_ok=True)
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as exc:
        raise SystemExit(
            f"Порт {PORT} занят. Закройте предыдущее окно проверки и запустите снова."
        ) from exc

    url = f"http://{HOST}:{PORT}/"
    print(f"Интерфейс: {url}", flush=True)
    print("Чтобы остановить, закройте это окно или нажмите Ctrl+C.", flush=True)
    threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
