import argparse
import base64
import json
import logging
import os
import shutil
import sqlite3
from email.parser import BytesParser
from email.policy import default
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import parse_qs, quote, urlsplit
from zipfile import BadZipFile

import requests
from PIL import Image, ImageOps

from .casting import Foundry, casting_check
from .drawing_variants import drawing_variants, select_variant
from .knowledge_import import import_document
from .knowledge_search import search_knowledge
from .knowledge_store import KnowledgeStore
from .knowledge_vectors import LocalEncoder, build_vectors
from .machining_time import calculate_operation
from .norm_sources import norm_sources
from .operation_draft import create_draft
from .pdf_card import build_pdf_card
from .pdf_geometry import review_pdf_geometry
from .pdf_input import PDF_TYPE, render_pdf
from .pipeline import analyze_image, configure_runtime
from .plant_catalog import Catalog, operation_resources
from .plant_documents import PlantDocuments
from .plant_experience import experience
from .plant_resources import check_text, lookup_resources
from .process_draft import ProcessUnavailable, build_process_draft
from .qwen import MODEL, validate
from .route_knowledge import RouteSearch, SearchLimits
from .route_revision import revise_route
from .rules import machine_hints, round_stock_check
from .source_regions import open_source_region
from .time_decisions import decide_time, revise_inputs
from .vision import TASK_SIZES

LOGGER = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_CARD_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 60_000_000
IMAGE_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG"}
STATIC_ASSETS = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/card-editor.js": "card-editor.js",
    "/draft.js": "draft.js",
    "/operation.js": "operation.js",
    "/plant-resources.js": "plant-resources.js",
    "/process-draft.js": "process-draft.js",
    "/process-editor.js": "process-editor.js",
    "/process-time.js": "process-time.js",
    "/route-standard.js": "route-standard.js",
    "/route-workspace.js": "route-workspace.js",
    "/engineer-view.js": Path(__file__).with_name("engineer_view.js"),
    "/knowledge.js": "knowledge.js",
    "/plant-archive.js": "plant-archive.js",
    "/style.css": "style.css",
}
ASSET_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


class AnalysisUnavailable(RuntimeError):
    pass


def process_upload(content_type, data):
    header = f"Content-Type: {content_type}\r\n\r\n".encode("latin-1")
    message = BytesParser(policy=default).parsebytes(header + data)
    parts = list(message.iter_parts())
    fields = {
        part.get_param("name", header="content-disposition"): part.get_payload(
            decode=True
        )
        for part in parts
    }
    if (
        len(parts) != 2
        or set(fields) != {"pdf", "changes"}
        or not all(fields.values())
    ):
        raise ValueError("Для пересборки нужны PDF и правки карточки.")
    if (
        len(fields["pdf"]) > MAX_UPLOAD_BYTES
        or len(fields["changes"]) > MAX_CARD_BYTES
    ):
        raise ValueError("Превышен размер PDF или правок карточки.")
    changes = json.loads(fields["changes"])
    if (
        not isinstance(changes, dict)
        or not {"records", "removed"} <= changes.keys()
    ):
        raise ValueError("Проверьте формат правок карточки.")
    return fields["pdf"], changes


def save_upload(data, content_type, path):
    try:
        with Image.open(
            BytesIO(data), formats=[IMAGE_TYPES[content_type]]
        ) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise ValueError("Лист должен содержать не более 60 Мп.")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.save(path)
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError(
            "Проверьте, что файл открывается как PNG или JPEG."
        ) from error


def drawing_file(data, content_type, path, page):
    if content_type == PDF_TYPE:
        return render_pdf(data, path, page=page)
    save_upload(data, content_type, path)
    return None


def preview_payload(path, source):
    with Image.open(path) as image:
        size = image.size
    preview = base64.b64encode(path.read_bytes()).decode("ascii")
    return {
        "image": f"data:image/png;base64,{preview}",
        "size": size,
        **({"source": source} if source else {}),
    }


class AnalysisServer(ThreadingHTTPServer):
    def __init__(self, address, settings):
        super().__init__(address, DrawingHandler)
        self.settings = settings
        self.analysis_lock = Lock()
        self.catalog = getattr(settings, "plant_catalog", Catalog())
        self.plant_documents = getattr(settings, "plant_documents", None)
        self.foundry = getattr(settings, "foundry", None)
        self.norms = getattr(settings, "norms", {})
        self.knowledge = getattr(settings, "knowledge", None)
        self.encoder = getattr(settings, "encoder", None)

    def check_stock(self, card):
        stock = card.get("stock") or {}
        if (
            card["document_type"] == "part_drawing"
            and stock.get("form") == "casting"
        ):
            return casting_check(stock, self.foundry)
        return round_stock_check(card)

    def configuration(self):
        weights = [self.settings.weights / f"{name}.pt" for name in TASK_SIZES]
        if self.settings.scene_weights:
            weights.append(self.settings.scene_weights)
        missing = [path.name for path in weights if not path.is_file()]
        has_key = bool(os.getenv("QWEN_API_KEY", "").strip())
        return {
            "available": has_key and not missing,
            "has_key": has_key,
            "knowledge": bool(self.knowledge),
            "plant_archive": bool(
                self.knowledge and "plant" in self.knowledge.access
            ),
            "missing_weights": missing,
            "model": os.getenv("QWEN_MODEL", MODEL),
            "pdf_available": bool(shutil.which("pdftoppm")),
            "plant_sources": {
                "pdf_pages": self.plant_documents.page_count
                if self.plant_documents
                else 0,
                "inventory": self.catalog.inventory is not None,
            },
        }

    def analyze(self, data, content_type, page=1, *, vision=False):
        settings = self.settings
        with TemporaryDirectory(prefix="engineer-helper-") as temporary:
            path = Path(temporary) / "drawing.png"
            source = drawing_file(data, content_type, path, page)
            preview = preview_payload(path, source)
            native = None if vision else self.pdf_card(path, source, preview)
            if native:
                return {**preview, **native}
            if (
                content_type == PDF_TYPE
                and not self.configuration()["available"]
            ):
                raise AnalysisUnavailable(
                    "Для листа без пригодного текстового слоя настройте Qwen и веса YOLO."
                )
            _, result = analyze_image(
                path,
                settings.weights,
                settings.device,
                settings.scene_weights,
                grouped_callouts=content_type == PDF_TYPE,
            )
            result["stock_check"] = self.check_stock(result["card"])
        keys = (
            "card",
            "regions",
            "size",
            "stock_check",
            "machine_hints",
            "model",
        )
        return {
            **{key: result[key] for key in keys},
            **{
                key: result[key]
                for key in (
                    "scan_dimension_skill",
                    "scan_dimension_skill_version",
                )
                if key in result
            },
            **preview,
        }

    def preview(self, data, content_type, page):
        with TemporaryDirectory(
            prefix="engineer-helper-preview-"
        ) as directory:
            path = Path(directory) / "drawing.png"
            source = drawing_file(data, content_type, path, page)
            preview = preview_payload(path, source)
            return {**preview, **(self.pdf_card(path, source, preview) or {})}

    def pdf_card(self, path, source, preview):
        if source is None:
            return None
        layout = {"raster": path}
        native = build_pdf_card(
            path.with_suffix(".pdf"),
            source["page"],
            preview["size"],
            layout=layout,
        )
        if native:
            variants = drawing_variants(source, layout)
            native["layout_issue"] = layout["issue"] if not variants else ""
            native["process_variants"] = [
                variant.public() for variant in variants
            ]
        return native

    def pdf_geometry(self, data, page, selected):
        if not os.getenv("QWEN_API_KEY", "").strip():
            raise AnalysisUnavailable(
                "Настройте подключение к Qwen для проверки выносок."
            )
        with TemporaryDirectory(
            prefix="engineer-helper-geometry-"
        ) as directory:
            path = Path(directory) / "drawing.png"
            source = render_pdf(data, path, page=page)
            with Image.open(path) as image:
                size = image.size
            native = build_pdf_card(path.with_suffix(".pdf"), page, size)
            if not native:
                raise ValueError(
                    "На этой странице нет пригодного текстового слоя."
                )
            return {
                **review_pdf_geometry(path, native, selected),
                "source": source,
            }

    def process_draft(
        self, data, page, identity=None, changes=None, *, client=None
    ):
        if not os.getenv("QWEN_API_KEY", "").strip():
            raise AnalysisUnavailable(
                "Настройте подключение к Qwen для техпроцесса."
            )
        with TemporaryDirectory(
            prefix="engineer-helper-process-"
        ) as directory:
            path = Path(directory) / "drawing.png"
            source = render_pdf(data, path, page=page)
            with Image.open(path) as image:
                size = image.size
            layout = {"raster": path}
            native = build_pdf_card(
                path.with_suffix(".pdf"), page, size, layout=layout
            )
            if not native:
                raise ValueError(
                    "Для маршрута нужен PDF с пригодным текстовым слоем."
                )
            variant = select_variant(source, identity, layout)
            native["profile_lines"] = layout.get("profile_lines", [])
            retrieval = None
            if self.knowledge:
                retrieval = RouteSearch(
                    self.knowledge,
                    self.encoder,
                    getattr(self.settings, "knowledge_limits", None),
                    use_model=getattr(self.settings, "knowledge_qwen", False),
                )
            result = build_process_draft(
                path,
                native,
                page,
                self.plant_documents,
                self.catalog,
                client=client,
                norms=self.norms,
                variant=variant,
                changes=changes,
                retrieval=retrieval,
            )
            versions = result.setdefault("versions", {})
            versions["drawing"] = sha256(data).hexdigest()
            versions["plant_documents"] = sorted(
                getattr(self.plant_documents, "paths", {})
            )
            return {**result, "source": source}


class DrawingHandler(BaseHTTPRequestHandler):
    def send_body(self, status, content_type, body, *, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(filename)}",
            )
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_body(status, "application/json; charset=utf-8", body)

    def do_GET(self):
        url = urlsplit(self.path)
        route = url.path
        if route == "/api/status":
            self.send_json(HTTPStatus.OK, self.server.configuration())
            return
        if route == "/api/plant-document":
            self.open_plant_document(parse_qs(url.query))
            return
        if route == "/api/plant-inventory":
            self.open_plant_inventory(parse_qs(url.query))
            return
        if route == "/api/process-variants":
            try:
                page = self.upload_page(PDF_TYPE)
            except ValueError as error:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            identity = parse_qs(url.query).get("sha256", [""])[0]
            variants = drawing_variants({"page": page, "sha256": identity})
            self.send_json(
                HTTPStatus.OK,
                {"variants": [variant.public() for variant in variants]},
            )
            return
        asset = STATIC_ASSETS.get(route)
        if asset is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        path = self.server.settings.client_dir / asset
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_body(HTTPStatus.OK, ASSET_TYPES[path.suffix], body)

    def do_POST(self):
        route = urlsplit(self.path).path
        if route == "/api/checks":
            self.check_card()
        elif route == "/api/analyze":
            self.analyze_drawing()
        elif route == "/api/preview":
            self.analyze_drawing(preview=True)
        elif route == "/api/pdf-geometry":
            self.analyze_drawing(geometry=True)
        elif route == "/api/operation-resources":
            self.lookup_operation()
        elif route == "/api/operation-draft":
            self.lookup_operation(save_draft=True)
        elif route == "/api/plant-resources":
            self.search_plant_resources()
        elif route == "/api/process-draft":
            self.analyze_drawing(process=True)
        elif route == "/api/process-revision":
            self.process_action(
                lambda payload: revise_route(
                    payload, book=self.server.norms.get("handbook")
                )
            )
        elif route == "/api/process-time":
            self.process_action(calculate_operation)
        elif route == "/api/route-time":
            self.process_action(revise_inputs)
        elif route == "/api/time-decision":
            self.process_action(
                lambda payload: decide_time(payload, self.server.knowledge)
            )
        elif route == "/api/experience" and self.server.knowledge:
            self.process_action(
                lambda payload: experience(self.server.knowledge, payload)
            )
        elif route == "/api/knowledge" and self.server.knowledge:
            self.process_action(self.knowledge_action)
        elif route == "/api/knowledge-upload" and self.server.knowledge:
            self.upload_knowledge()
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def upload_knowledge(self):
        length = self.headers.get("Content-Length", "")
        if (
            self.headers.get_content_type() != "multipart/form-data"
            or self.headers.get("X-Engineer-Upload") != "knowledge"
            or not length.isascii()
            or not length.isdecimal()
            or len(length) > 10
            or not 0 < int(length) <= 64 * 1024 * 1024
        ):
            self.send_json(
                400, {"error": "Выберите справочник и описание до 64 МБ"}
            )
            return
        try:
            self.connection.settimeout(45)
            header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n"
            message = BytesParser(policy=default).parsebytes(
                header.encode("latin-1") + self.rfile.read(int(length))
            )
            parts = {
                part.get_param(
                    "name", header="content-disposition"
                ): part.get_payload(decode=True)
                for part in message.iter_parts()
            }
            metadata = json.loads(parts["metadata"])
            options = json.loads(parts.get("options", b"{}"))
            if not isinstance(metadata, dict) or not isinstance(options, dict):
                raise TypeError("Проверьте описание редакции и структуру")
            revision = import_document(
                self.server.knowledge,
                metadata,
                parts["original"],
                exported=parts.get("export"),
                options=options,
            )
        except PermissionError:
            self.send_json(403, {"error": "Недоступная область хранения"})
        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
            AttributeError,
            IndexError,
            BadZipFile,
        ) as error:
            self.send_json(
                400, {"error": f"Проверьте файл и описание · {error}"}
            )
        else:
            self.send_json(201, {"id": revision})

    def knowledge_action(self, payload):
        store = self.server.knowledge
        action = payload["action"]
        if action == "search":
            return search_knowledge(
                store,
                payload["question"],
                encoder=self.server.encoder,
                kinds=payload.get("kinds", []),
                parameter=payload.get("parameter"),
                unit=payload.get("unit"),
                conditions=payload.get("conditions"),
            )
        if action == "open":
            return open_source_region(
                store, payload["id"], preview=payload.get("preview") is True
            )
        if action == "list":
            return {
                "active": store.editions(),
                "editions": store.editions(active=False),
            }
        if action == "preview":
            return {
                "items": store.preview(
                    payload["id"], offset=int(payload.get("offset", 0))
                )
            }
        if action == "activate":
            store.activate(payload["id"], payload["author"])
            return {"active": store.editions()}
        if action == "vectors" and self.server.encoder:
            return {"indexed": build_vectors(store, self.server.encoder)}
        raise ValueError("Неизвестное действие со справочником")

    def process_action(self, action):
        payload = self.read_card_payload()
        if payload is None:
            return
        try:
            result = action(payload)
        except PermissionError:
            self.send_json(
                HTTPStatus.FORBIDDEN, {"error": "Нет доступа к редакции"}
            )
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except (
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            OverflowError,
        ):
            self.send_json(
                HTTPStatus.BAD_REQUEST, {"error": "Проверьте поля маршрута."}
            )
        else:
            self.send_json(HTTPStatus.OK, result)

    def read_card_payload(self):
        if self.headers.get_content_type() != "application/json":
            self.send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "Ожидается карточка в JSON."},
            )
            return None
        length = self.headers.get("Content-Length", "")
        if (
            not length.isascii()
            or not length.isdecimal()
            or len(length) > 10
            or not 0 < int(length) <= MAX_CARD_BYTES
        ):
            self.send_json(
                HTTPStatus.BAD_REQUEST, {"error": "Неверный размер карточки."}
            )
            return None
        try:
            self.connection.settimeout(30)
            payload = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError, TimeoutError):
            self.send_json(
                HTTPStatus.BAD_REQUEST, {"error": "Проверьте JSON."}
            )
            return None
        if not isinstance(payload, dict):
            self.send_json(
                HTTPStatus.BAD_REQUEST, {"error": "Ожидается объект JSON."}
            )
            return None
        return payload

    def open_plant_document(self, query):
        identity = query.get("id", [""])[0]
        index = self.server.plant_documents
        try:
            body = index.document(identity) if index else None
        except OSError:
            body = None
        if body is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_body(HTTPStatus.OK, PDF_TYPE, body)

    def open_plant_inventory(self, query):
        identity = query.get("id", [""])[0]
        path = getattr(self.server.settings, "tool_inventory", None)
        catalog = self.server.catalog.inventory
        if (
            not path
            or not catalog
            or identity != catalog[0]["source"].get("file_id")
        ):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            body = path.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if sha256(body).hexdigest() != identity:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_body(
            HTTPStatus.OK,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            body,
            filename=path.name,
        )

    def search_plant_resources(self):
        payload = self.read_card_payload()
        if payload is None:
            return
        question = check_text(payload.get("question"), 500)
        context = payload.get("context", "")
        use_qwen = payload.get("use_qwen", False)
        if (
            not question
            or not isinstance(context, str)
            or len(context) > 2500
            or not isinstance(use_qwen, bool)
        ):
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "error": "Введите запрос до 500 знаков и контекст до 2500 знаков."
                },
            )
            return
        documents, catalog = self.server.plant_documents, self.server.catalog
        if documents is None and catalog.inventory is None:
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "error": "Подключите PDF оборудования или складской Excel на сервере."
                },
            )
            return
        self.connection.settimeout(None)
        try:
            result = lookup_resources(
                documents, catalog, question, context, use_qwen
            )
        except sqlite3.Error:
            LOGGER.error("Plant document index unavailable")
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "error": "Локальный индекс недоступен. Перезапустите сервер."
                },
            )
        else:
            self.send_json(HTTPStatus.OK, result)

    def lookup_operation(self, *, save_draft=False):
        payload = self.read_card_payload()
        if payload is None:
            return
        dimension = payload.get("dimension")
        if not isinstance(dimension, dict) or not all(
            isinstance(dimension.get(key), str) and len(dimension[key]) <= 500
            for key in ("raw", "feature", "region")
        ):
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Проверьте подпись и её привязку."},
            )
            return
        try:
            if save_draft:
                result = create_draft(
                    dimension, self.server.catalog, payload.get("fields")
                )
            else:
                result = operation_resources(dimension, self.server.catalog)
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        else:
            self.send_json(HTTPStatus.OK, result)

    def check_card(self):
        payload = self.read_card_payload()
        if payload is None:
            return
        try:
            regions = payload["regions"]
            if not isinstance(regions, dict) or not all(
                isinstance(region, dict)
                and isinstance(region.get("class"), str)
                for region in regions.values()
            ):
                raise ValueError("Неверные области карточки.")
            card = validate(payload["card"], regions, allow_unlinked=True)
            stock_check = self.server.check_stock(card)
            hints = machine_hints(card, stock_check, regions)
        except (ValueError, KeyError, TypeError):
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "error": "Не удалось пересчитать проверки. Проверьте поля карточки."
                },
            )
        else:
            self.send_json(
                HTTPStatus.OK,
                {"stock_check": stock_check, "machine_hints": hints},
            )

    def upload_page(self, content_type):
        if content_type != PDF_TYPE:
            return 1
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        values = query.get("page", ["1"])
        if (
            len(values) != 1
            or not values[0].isascii()
            or not values[0].isdecimal()
        ):
            raise ValueError("Укажите положительный номер страницы PDF.")
        if len(values[0]) > 4 or int(values[0]) < 1:
            raise ValueError("Укажите номер страницы PDF от 1 до 9999.")
        return int(values[0])

    def analyze_drawing(self, *, preview=False, geometry=False, process=False):
        content_type = self.headers.get_content_type()
        multipart = process and content_type == "multipart/form-data"
        if multipart:
            content_type = PDF_TYPE
        length = self.headers.get("Content-Length", "")
        if content_type not in IMAGE_TYPES and content_type != PDF_TYPE:
            self.send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "Загрузите PDF, PNG или JPEG."},
            )
            return
        if (geometry or process) and content_type != PDF_TYPE:
            self.send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "Выберите исходный PDF."},
            )
            return
        if len(length) > 10 or not length.isascii() or not length.isdecimal():
            self.send_json(
                HTTPStatus.BAD_REQUEST, {"error": "Укажите размер файла."}
            )
            return
        length = int(length)
        limit = (
            MAX_UPLOAD_BYTES + MAX_CARD_BYTES + 4096
            if multipart
            else MAX_UPLOAD_BYTES
        )
        if length == 0 or length > limit:
            self.send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "Размер файла должен быть от 1 байта до 16 МБ."},
            )
            return
        if (
            not preview
            and content_type != PDF_TYPE
            and not self.server.configuration()["available"]
        ):
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "Настройте ключ Qwen и веса YOLO на сервере."},
            )
            return
        if not preview and not self.server.analysis_lock.acquire(
            blocking=False
        ):
            self.send_json(
                HTTPStatus.CONFLICT,
                {"error": "Сервер уже обрабатывает один лист."},
            )
            return
        try:
            page = self.upload_page(content_type)
            if geometry:
                selected = parse_qs(urlsplit(self.path).query).get(
                    "region", []
                )
                if not 1 <= len(selected) <= 6 or not all(
                    len(key) <= 16
                    and key.startswith("pdf")
                    and key[3:].isascii()
                    and key[3:].isdecimal()
                    for key in selected
                ):
                    raise ValueError(
                        "Выберите от одной до шести областей PDF."
                    )
            self.connection.settimeout(30)
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError("Загрузка файла прервалась.")
            self.connection.settimeout(None)
            if preview:
                result = self.server.preview(data, content_type, page)
            elif geometry:
                result = self.server.pdf_geometry(
                    data, page, list(dict.fromkeys(selected))
                )
            elif process:
                changes = None
                if multipart:
                    data, changes = process_upload(
                        self.headers["Content-Type"], data
                    )
                    if (
                        changes.get("sha256") != sha256(data).hexdigest()
                        or changes.get("page") != page
                    ):
                        raise ValueError("Правки относятся к другому листу.")
                identities = parse_qs(
                    urlsplit(self.path).query, keep_blank_values=True
                ).get("variant", [])
                if len(identities) > 1:
                    raise ValueError("Выберите одно исполнение чертежа.")
                result = self.server.process_draft(
                    data, page, identities[0] if identities else None, changes
                )
            elif content_type == PDF_TYPE:
                mode = parse_qs(urlsplit(self.path).query).get("mode", [])
                if mode == ["vision"]:
                    result = self.server.analyze(
                        data, content_type, page, vision=True
                    )
                else:
                    result = self.server.analyze(data, content_type, page)
            else:
                result = self.server.analyze(data, content_type)
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except AnalysisUnavailable as error:
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(error)}
            )
        except ProcessUnavailable as error:
            LOGGER.warning(
                "Qwen process draft failed: %s", type(error.__cause__).__name__
            )
            self.send_json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        except sqlite3.Error:
            LOGGER.error("Plant document index unavailable")
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "error": "Локальный индекс недоступен. Перезапустите сервер."
                },
            )
        except (OSError, RuntimeError, requests.RequestException) as error:
            LOGGER.error("Drawing analysis failed: %s", type(error).__name__)
            self.send_json(
                HTTPStatus.BAD_GATEWAY,
                {
                    "error": "Не удалось открыть лист на сервере."
                    if preview
                    else "Анализ завершился ошибкой. Проверьте устройство YOLO и подключение к API Qwen."
                },
            )
        else:
            self.send_json(HTTPStatus.OK, result)
        finally:
            if not preview:
                self.server.analysis_lock.release()


def main():
    root = Path.cwd()
    parser = argparse.ArgumentParser(
        description="Run the local drawing prototype."
    )
    parser.add_argument("--client-dir", type=Path, default=root / "client")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--weights", type=Path, default=root / "weights")
    parser.add_argument("--machine-catalog", type=Path)
    parser.add_argument("--tool-inventory", type=Path)
    parser.add_argument("--capabilities", type=Path)
    parser.add_argument("--handbook", type=Path)
    parser.add_argument("--knowledge-db", type=Path)
    parser.add_argument("--knowledge-plant", action="store_true")
    parser.add_argument("--knowledge-encoder", type=Path)
    parser.add_argument("--knowledge-qwen", action="store_true")
    parser.add_argument(
        "--knowledge-prefetch",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--knowledge-rounds", type=int, choices=range(4), default=3
    )
    parser.add_argument("--knowledge-seconds", type=float, default=180)
    parser.add_argument("--knowledge-tokens", type=int, default=48000)
    parser.add_argument("--knowledge-rubles", type=float, default=4)
    parser.add_argument("--plant-pdf", type=Path, action="append", default=[])
    parser.add_argument(
        "--plant-index",
        type=Path,
        default=root / ".local/plant-case/index.sqlite3",
    )
    parser.add_argument("--foundry-capability", type=Path)
    parser.add_argument("--scene-weights", type=Path)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--port", type=int, default=8765)
    settings = parser.parse_args()
    if settings.knowledge_db:
        settings.knowledge_limits = SearchLimits(
            seconds=settings.knowledge_seconds,
            tokens=settings.knowledge_tokens,
            rubles=settings.knowledge_rubles,
            prefetch=settings.knowledge_prefetch,
            rounds=settings.knowledge_rounds,
        )
        access = (
            ("general", "plant") if settings.knowledge_plant else ("general",)
        )
        settings.knowledge = KnowledgeStore(
            settings.knowledge_db, access=access
        )
        if settings.knowledge_encoder:
            try:
                settings.encoder = LocalEncoder(settings.knowledge_encoder)
            except Exception as error:  # noqa: BLE001 - optional ONNX runtime
                LOGGER.warning("Продолжаем с FTS5, E5 недоступна · %s", error)
    if not (settings.client_dir / "index.html").is_file():
        parser.error(
            "Запустите из корня репозитория или укажите --client-dir."
        )
    try:
        settings.plant_catalog = Catalog.from_paths(
            settings.machine_catalog, settings.tool_inventory
        )
        settings.norms = norm_sources(settings.capabilities, settings.handbook)
        if settings.capabilities:
            settings.plant_pdf.append(settings.capabilities)
        if settings.plant_pdf:
            settings.plant_documents = PlantDocuments(
                settings.plant_index, settings.plant_pdf
            )
        if settings.foundry_capability:
            settings.foundry = Foundry.load(settings.foundry_capability)
    except (OSError, TypeError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    configure_runtime(root, settings.env_file)
    with AnalysisServer(("127.0.0.1", settings.port), settings) as server:
        print(
            f"EngineerHelper · http://127.0.0.1:{server.server_port}",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
