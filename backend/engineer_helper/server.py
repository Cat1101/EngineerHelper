import argparse
import base64
import json
import logging
import os
import re
import shutil
import sqlite3
import ssl
from email.parser import BytesParser
from email.policy import default
from hashlib import sha256
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import parse_qs, quote, urlsplit
from zipfile import BadZipFile

import requests
from PIL import Image, ImageOps

from .auth import (
    Authentication,
    AuthSettings,
    InvalidLogin,
    ProviderUnavailable,
    matches,
)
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
from .pdf_requirements import visible_groups
from .pipeline import analyze_image, configure_runtime
from .plant_catalog import Catalog, operation_resources
from .plant_documents import PlantDocuments
from .plant_experience import experience
from .plant_resources import check_text, lookup_resources
from .process_draft import ProcessUnavailable, build_process_draft
from .qwen import MODEL, TITLE_FIELDS, validate
from .route_knowledge import RouteSearch, SearchLimits
from .route_revision import revise_route
from .rules import machine_hints, round_stock_check
from .source_regions import open_source_region
from .time_decisions import decide_time, revise_inputs
from .vision import TASK_SIZES
from .work import SNAPSHOT_LIMIT, WorkError, WorkStore, forbidden

LOGGER = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_CARD_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 60_000_000
IMAGE_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG"}
STATIC_ASSETS = {
    "/": "index.html",
    "/index.html": "index.html",
    "/work.js": "work.js",
    "/api.js": "api.js",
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
    "/cowork-review.html": "cowork-review.html",
    "/cowork-review.js": "cowork-review.js",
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


def check_process_changes(changes, data, page):
    if changes is None:
        return None
    if (
        not isinstance(changes, dict)
        or not {"records", "removed"} <= changes.keys()
    ):
        raise ValueError("Проверьте список правок инженера.")
    if (
        changes.get("sha256") != sha256(data).hexdigest()
        or changes.get("page") != page
    ):
        raise ValueError("Правки относятся к другому листу.")
    return changes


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
    def __init__(self, address, settings, *, authentication=None):
        super().__init__(address, DrawingHandler)
        self.settings = settings
        self.authentication = authentication
        self.works = getattr(settings, "work_store", None)
        self.analysis_lock = Lock()
        self.progress_lock = Lock()
        self.active_build = None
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
            native["pdf_text"]["requirements"] = {
                variant.id if variant else "": visible_groups(
                    layout.get("requirements", []), preview["size"], variant
                )
                for variant in variants or (None,)
            }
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
        self, data, page, identity=None, changes=None, *, client=None,
        progress=None,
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
                progress=progress,
            )
            versions = result.setdefault("versions", {})
            versions["drawing"] = sha256(data).hexdigest()
            versions["plant_documents"] = sorted(
                getattr(self.plant_documents, "paths", {})
            )
            return {**result, "source": source}


class DrawingHandler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        path = self.path.partition("?")[0]
        self.log_message(
            '"%s %s %s" %s %s',
            self.command,
            path,
            self.request_version,
            code,
            size,
        )

    def send_body(
        self, status, content_type, body, *, filename=None, headers=()
    ):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers:
            self.send_header(name, value)
        if filename:
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(filename)}",
            )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, payload, *, headers=()):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_body(
            status, "application/json; charset=utf-8", body, headers=headers
        )

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def do_HEAD(self):
        self.dispatch()

    def dispatch(self):
        self.auth = self.server.authentication
        if self.auth is None:
            self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
            return
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() != self.auth.host:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        if not self.path.startswith("/"):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        url = urlsplit(self.path)
        if url.path.startswith("/api/"):
            if not self.authorize_api():
                return
            if url.path == "/api/work" or url.path.startswith("/api/work/"):
                self.work_route(url)
            elif self.command == "GET":
                self.get_api(url)
            elif self.command == "POST":
                self.post_api(url.path)
            else:
                self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)
        elif self.command == "GET" and url.path == "/auth/login":
            self.start_login(url.query)
        elif self.command == "GET" and url.path == "/auth/callback":
            self.login_callback(url.query)
        elif self.command in ("GET", "HEAD"):
            self.get_asset(url.path)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def cookie_value(self, name):
        try:
            cookies = SimpleCookie(
                "; ".join(self.headers.get_all("Cookie", []))
            )
        except CookieError:
            return ""
        return cookies[name].value if name in cookies else ""

    def session_required(self):
        self.send_json(
            HTTPStatus.UNAUTHORIZED, {"error": "Войдите через Keycloak."}
        )

    def authorize_api(self):
        self.session_id = self.cookie_value(self.auth.session_cookie)
        self.session = self.auth.get_session(self.session_id)
        if self.session is None:
            self.session_required()
            return False
        if (
            self.path.partition("?")[0] not in {"/api/session", "/api/logout"}
            and not self.session.account.roles
        ):
            self.send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "Назначьте роль EngineerHelper в Keycloak."},
            )
            return False
        if (
            self.command != "POST"
            and "X-CSRF-Token" in self.headers
            and not matches(
                self.headers["X-CSRF-Token"], self.session.csrf_token
            )
        ):
            self.session_required()
            return False
        if self.command == "POST" and not (
            self.headers.get_all("Origin", []) == [self.auth.settings.origin]
            and matches(
                self.headers.get("X-CSRF-Token", ""), self.session.csrf_token
            )
        ):
            self.send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "code": "csrf",
                    "error": "Не удалось проверить запрос. Обновите страницу.",
                },
            )
            return False
        if urlsplit(self.path).path != "/api/logout":
            try:
                self.auth.provider_endpoints()
            except ProviderUnavailable:
                self.send_json(
                    503,
                    {
                        "code": "provider",
                        "error": "Keycloak недоступен. Повторите вход позже.",
                    },
                )
                return False
            if self.auth.get_session(self.session_id) is None:
                self.session_required()
                return False
        return True

    def auth_redirect(self, location, *cookies):
        headers = [
            ("Location", location),
            *(("Set-Cookie", value) for value in cookies),
        ]
        self.send_body(
            HTTPStatus.SEE_OTHER,
            "text/plain; charset=utf-8",
            b"",
            headers=headers,
        )

    def auth_error(self, status, message, cookie=None):
        body = (
            '<!doctype html><html lang="ru"><meta charset="utf-8">'
            f"<title>Вход в EngineerHelper</title><p>{message}</p>"
            '<p><a href="/">Вернуться в EngineerHelper</a></p></html>'
        ).encode()
        headers = [("Set-Cookie", cookie)] if cookie else []
        self.send_body(
            status, "text/html; charset=utf-8", body, headers=headers
        )

    @staticmethod
    def login_destination(review_id):
        if re.fullmatch(r"[a-f0-9]{32}", review_id):
            return f"/cowork-review.html?id={review_id}"
        return "/"

    def start_login(self, query):
        match = re.fullmatch(r"review=([a-f0-9]{32})", query)
        review_id = match.group(1) if match else ""
        if self.auth.get_session(self.cookie_value(self.auth.session_cookie)):
            self.auth_redirect(self.login_destination(review_id))
            return
        try:
            url, cookie = self.auth.begin_login(
                self.cookie_value(self.auth.login_cookie),
                review_id=review_id,
            )
        except ProviderUnavailable:
            self.auth_error(
                HTTPStatus.BAD_GATEWAY, "Keycloak недоступен. Повторите вход."
            )
            return
        self.auth_redirect(url, cookie)

    def login_callback(self, query):
        clear_login = None
        try:
            params = parse_qs(query, keep_blank_values=True, max_num_fields=16)
            states = params.get("state", [])
            if len(states) != 1 or self.auth.get_session(
                self.cookie_value(self.auth.session_cookie)
            ):
                raise InvalidLogin
            login = self.auth.consume_login(
                self.cookie_value(self.auth.login_cookie), states[0]
            )
            clear_login = self.auth.cookie(self.auth.login_cookie, "", 0)
            codes = params.get("code", [])
            if (
                "error" in params
                or len(codes) != 1
                or not codes[0]
                or params.get("iss", [self.auth.settings.issuer])
                != [self.auth.settings.issuer]
            ):
                raise InvalidLogin
            identity, _ = self.auth.finish_login(login, codes[0])
        except ValueError:
            self.auth_error(
                HTTPStatus.BAD_REQUEST,
                "Вход не подтверждён. Начните вход заново.",
                clear_login,
            )
        except ProviderUnavailable:
            self.auth_error(
                HTTPStatus.BAD_GATEWAY,
                "Keycloak недоступен. Повторите вход.",
                clear_login,
            )
        else:
            session_cookie = self.auth.cookie(
                self.auth.session_cookie,
                identity,
                self.auth.settings.session_seconds,
            )
            self.auth_redirect(
                self.login_destination(login.review_id),
                clear_login,
                session_cookie,
            )

    def run_process(self, data, page, variant, changes, work_id=None):
        # analysis_lock admits one build at a time. Never retain past sessions.
        token = self.headers.get("X-Build-Id", "")
        if not token:
            return self.server.process_draft(data, page, variant, changes)
        if not re.fullmatch(r"[a-f0-9]{32}", token):
            raise ValueError("Некорректный идентификатор сборки.")

        def report(stage):
            with self.server.progress_lock:
                self.server.active_build = (
                    self.session_id, token, work_id, stage
                )

        report("Чтение листа")
        try:
            return self.server.process_draft(
                data, page, variant, changes, progress=report
            )
        finally:
            with self.server.progress_lock:
                self.server.active_build = None

    def process_progress(self):
        token = self.headers.get("X-Build-Id")
        with self.server.progress_lock:
            active = self.server.active_build
        stage = None
        if active and active[:2] == (self.session_id, token):
            _, _, work_id, stage = active
            if work_id:
                store = self.server.works
                try:
                    with store.connect() as db:
                        store.record(db, self.session.account, work_id)
                except WorkError:
                    stage = None
        self.send_json(HTTPStatus.OK, {"stage": stage})

    def get_api(self, url):
        route = url.path
        if route == "/api/process-progress":
            self.process_progress()
            return
        if route == "/api/session":
            if self.server.works:
                try:
                    self.server.works.register(self.session.account)
                except sqlite3.Error:
                    self.send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "Хранилище работ недоступно."},
                    )
                    return
            self.send_json(
                HTTPStatus.OK, self.auth.session_payload(self.session)
            )
            return
        if route == "/api/status":
            self.send_json(HTTPStatus.OK, self.server.configuration())
            return
        if route == "/api/plant-document":
            self.open_plant_document(parse_qs(url.query))
            return
        if route == "/api/inventory-search":
            query = parse_qs(url.query).get("q", [""])[0].strip()
            catalog = self.server.catalog
            if not query or len(query) > 160:
                self.send_json(400, {"error": "Укажите название до 160 знаков."})
            elif catalog.inventory is None:
                self.send_json(503, {"error": "Складская ведомость не подключена."})
            else:
                items = catalog.find_inventory(query, limit=20)
                self.send_json(200, {"items": items})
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
        self.send_error(HTTPStatus.NOT_FOUND)

    def get_asset(self, route):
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

    def post_api(self, route):
        if route == "/api/logout":
            session = self.auth.remove_session(self.session_id)
            if session is None:
                self.session_required()
                return
            cookie = self.auth.cookie(self.auth.session_cookie, "", 0)
            self.send_json(
                HTTPStatus.OK,
                {"logout_url": session.logout_url},
                headers=[("Set-Cookie", cookie)],
            )
        elif route == "/api/checks":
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
                    payload,
                    book=self.server.norms.get("handbook"),
                    inventory=self.server.catalog.inventory,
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
            self.process_action(self.experience_action)
        elif route == "/api/knowledge" and self.server.knowledge:
            self.process_action(self.knowledge_action)
        elif route == "/api/knowledge-upload" and self.server.knowledge:
            if self.senior:
                self.upload_knowledge()
            else:
                self.send_json(
                    403, {"error": "Загрузка доступна старшему технологу."}
                )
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

    @property
    def senior(self):
        return "senior_engineer" in self.session.account.roles

    def experience_action(self, payload):
        action = payload["action"]
        if action not in {"analogues", "observe"} and not self.senior:
            raise PermissionError
        if action == "archive":
            if not self.server.works or not isinstance(
                payload.get("work_id"), str
            ):
                raise PermissionError
            try:
                state = self.server.works.get(
                    self.session.account, payload["work_id"]
                )
            except WorkError as error:
                raise PermissionError from error
            work = state["work"]
            if work["status"] != "approved" or work["revision"] != payload.get(
                "revision"
            ):
                raise PermissionError
            snapshot = state["snapshot"]
            variant = payload.get("variant") or snapshot.get("process_variant")
            run = (snapshot.get("process_runs") or {}).get(variant)
            if variant and not run:
                raise ValueError(
                    "Исполнение отсутствует в утверждённой версии."
                )
            draft = run.get("draft") if run else snapshot.get("process_draft")
            if not draft or (
                run.get("stale") if run else snapshot.get("process_stale")
            ):
                raise ValueError("Нет актуального маршрута.")
            event = state["history"][0]
            payload["draft"] = {
                **draft,
                "status": "approved",
                "approval": {
                    "author": event["actor"]["display_name"],
                    "at": event["at"],
                    "note": f"Работа {work['id']} · версия {work['approved_version']}",
                },
            }
        return experience(self.server.knowledge, payload)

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
        if not self.senior:
            raise PermissionError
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
            payload["author"] = self.session.account.display_name[:120]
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

    def read_card_payload(self, limit=MAX_CARD_BYTES):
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
            or not 0 < int(length) <= limit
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

    def work_route(self, url):
        account, store = self.session.account, self.server.works
        if store is None:
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "Хранилище работ недоступно."},
            )
            return
        route = url.path.removeprefix("/api/work")
        try:
            if re.fullmatch(
                r"/catalog/[a-f0-9]{32}", route
            ) and self.command in {"GET", "POST"}:
                from .cowork_store import review

                self.send_json(
                    HTTPStatus.OK,
                    review(
                        store,
                        account,
                        route.split("/")[-1],
                        self.command == "POST",
                    ),
                )
            elif route == "" and self.command == "GET":
                status = parse_qs(url.query).get("status", [""])[0]
                self.send_json(
                    HTTPStatus.OK, {"works": store.list(account, status)}
                )
            elif route == "" and self.command == "POST":
                self.create_work()
            elif route == "/engineers" and self.command == "GET":
                self.send_json(
                    HTTPStatus.OK, {"engineers": store.engineers(account)}
                )
            else:
                match = re.fullmatch(r"/([a-f0-9]{32})(?:/([a-z]+))?", route)
                if not match:
                    raise WorkError(
                        HTTPStatus.NOT_FOUND, "Страница не найдена."
                    )
                work_id, action = match.groups()
                if self.command in {"GET", "HEAD"}:
                    self.read_work(work_id, action, url.query)
                elif action in {
                    "save",
                    "assign",
                    "submit",
                    "return",
                    "approve",
                    "analyze",
                    "geometry",
                    "process",
                }:
                    payload = self.read_card_payload(
                        SNAPSHOT_LIMIT + 1024
                        if action == "save"
                        else MAX_CARD_BYTES
                    )
                    if payload is None:
                        return
                    if action in {"analyze", "geometry", "process"}:
                        result = self.analyze_work(work_id, action, payload)
                    else:
                        result = store.change(
                            account, work_id, action, payload
                        )
                    self.send_json(HTTPStatus.OK, result)
                else:
                    raise WorkError(
                        HTTPStatus.NOT_FOUND, "Действие не найдено."
                    )
        except WorkError as error:
            self.send_json(error.status, {"error": str(error)})
        except (ValueError, RecursionError, TimeoutError) as error:
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": str(error) or "Проверьте данные работы."},
            )
        except AnalysisUnavailable as error:
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(error)}
            )
        except (OSError, sqlite3.Error) as error:
            LOGGER.error("Work storage unavailable: %s", type(error).__name__)
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "error": "Не удалось открыть хранилище или подготовить лист."
                },
            )
        except (
            ProcessUnavailable,
            RuntimeError,
            requests.RequestException,
        ) as error:
            LOGGER.error("Work analysis failed: %s", type(error).__name__)
            self.send_json(
                HTTPStatus.BAD_GATEWAY,
                {"error": "Не удалось обработать лист. Повторите попытку."},
            )

    def read_work(self, work_id, action, query):
        store, account = self.server.works, self.session.account
        if action in {"source", "sheet"}:
            row, body = store.file(account, work_id, sheet=action == "sheet")
            self.send_body(
                HTTPStatus.OK,
                "image/png" if action == "sheet" else row["content_type"],
                body,
                filename=row["filename"] if action == "source" else None,
            )
        elif action == "variants":
            row, original = store.file(account, work_id)
            preview = self.server.preview(
                original, row["content_type"], row["page"]
            )
            self.send_json(
                HTTPStatus.OK,
                {
                    "variants": preview.get("process_variants", []),
                    "layout_issue": preview.get("layout_issue", ""),
                    "requirements": preview.get("pdf_text", {}).get(
                        "requirements", {}
                    ),
                },
            )
        elif action is None:
            values = parse_qs(query, keep_blank_values=True).get("version")
            if values is not None and (
                len(values) != 1
                or not re.fullmatch(r"[1-9][0-9]{0,8}", values[0])
            ):
                raise ValueError("Укажите номер версии.")
            version = int(values[0]) if values else None
            self.send_json(HTTPStatus.OK, store.get(account, work_id, version))
        else:
            raise WorkError(HTTPStatus.NOT_FOUND, "Страница не найдена.")

    def work_form(self):
        content_type = self.headers.get("Content-Type", "")
        if (
            self.headers.get_content_type() != "multipart/form-data"
            or "\r" in content_type
            or "\n" in content_type
        ):
            raise WorkError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "Ожидается форма с исходным файлом.",
            )
        length = self.headers.get("Content-Length", "")
        if (
            not re.fullmatch(r"[0-9]{1,9}", length)
            or not 0 < int(length) <= MAX_UPLOAD_BYTES + SNAPSHOT_LIMIT + 65536
        ):
            raise WorkError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "Размер исходного файла должен быть до 16 МБ.",
            )
        self.connection.settimeout(30)
        body = self.rfile.read(int(length))
        self.connection.settimeout(None)
        if len(body) != int(length):
            raise ValueError("Загрузка файла прервалась.")
        form = BytesParser(policy=default).parsebytes(
            b"Content-Type: "
            + content_type.encode("latin-1")
            + b"\r\n\r\n"
            + body
        )
        if not form.is_multipart() or form.defects:
            raise ValueError("Проверьте форму загрузки.")
        parts = {}
        for part in form.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if (
                name in parts
                or name
                not in {"file", "title", "page", "assignee", "snapshot"}
                or part.is_multipart()
            ):
                raise ValueError("Проверьте поля загрузки.")
            parts[name] = part
        return parts

    def create_work(self):
        parts = self.work_form()
        file = parts.pop("file", None)
        if file is None:
            raise ValueError("Загрузите исходный чертёж.")
        content_type = file.get_content_type()
        if content_type not in IMAGE_TYPES and content_type != PDF_TYPE:
            raise WorkError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "Загрузите PDF, PNG или JPEG.",
            )
        original = file.get_payload(decode=True)
        if not 0 < len(original) <= MAX_UPLOAD_BYTES:
            raise WorkError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "Размер исходного файла должен быть до 16 МБ.",
            )
        filename = PureWindowsPath(file.get_filename() or "drawing").name
        if (
            not filename
            or len(filename) > 255
            or any(ord(char) < 32 for char in filename)
        ):
            raise ValueError("Проверьте имя исходного файла.")
        fields = {
            key: part.get_payload(decode=True).decode("utf-8")
            for key, part in parts.items()
        }
        account = self.session.account
        if fields.get("assignee") and "senior_engineer" not in account.roles:
            raise forbidden()
        page = fields.get("page", "1") if content_type == PDF_TYPE else "1"
        if not re.fullmatch(r"[1-9][0-9]{0,3}", page):
            raise ValueError("Укажите номер страницы PDF от 1 до 9999.")
        page = int(page)
        preview = self.server.preview(original, content_type, page)
        sheet = base64.b64decode(preview.pop("image").partition(",")[2])
        origin = {
            "page": page,
            "sha256": sha256(original).hexdigest(),
            **preview.get("source", {}),
        }
        if "snapshot" in fields:
            snapshot = json.loads(fields["snapshot"])
            if not isinstance(snapshot, dict):
                raise ValueError("Проверьте локальный черновик.")
            saved_source = snapshot.get("source") or {}
            if not isinstance(saved_source, dict) or any(
                saved_source.get(key, origin[key]) != origin[key]
                for key in ("page", "sha256")
            ):
                raise ValueError(
                    "Выберите исходный файл и страницу этого черновика."
                )
            for key in ("layout_issue", "process_variants", "pdf_text"):
                if key in preview:
                    snapshot[key] = preview[key]
        else:
            snapshot = preview
            if "card" not in snapshot:
                snapshot.update(
                    {
                        "card": {
                            "document_type": "part_drawing",
                            "title": dict.fromkeys(TITLE_FIELDS),
                            "stock": None,
                            "dimensions": [],
                            "requirements": [],
                            "operations": [],
                            "review": [],
                        },
                        "regions": {},
                        "manual": True,
                        "machine_hints": [],
                        "stock_check": {"status": "not_applicable"},
                    }
                )
        work = self.server.works.create(
            account,
            {
                "title": fields.get("title", ""),
                "assignee": fields.get("assignee"),
                "page": page,
                "filename": filename,
                "content_type": content_type,
                "size": preview["size"],
                "source": origin,
                "variants": preview.get("process_variants") or [],
            },
            snapshot,
            original,
            sheet,
        )
        self.send_json(HTTPStatus.CREATED, {"work": work})

    def analyze_work(self, work_id, action, payload):
        revision = payload.get("revision")
        if type(revision) is not int:
            raise ValueError("Укажите номер состояния карточки.")
        work, original = self.server.works.file(
            self.session.account, work_id, revision=revision
        )
        content_type, page = work["content_type"], work["page"]
        if action in {"geometry", "process"} and content_type != PDF_TYPE:
            raise ValueError("Для этой операции нужен исходный PDF.")
        if (
            action == "analyze"
            and content_type != PDF_TYPE
            and not self.server.configuration()["available"]
        ):
            raise AnalysisUnavailable(
                "Настройте ключ Qwen и веса YOLO на сервере."
            )
        if not self.server.analysis_lock.acquire(blocking=False):
            raise WorkError(
                HTTPStatus.CONFLICT, "Сервер уже обрабатывает один лист."
            )
        try:
            if action == "process":
                variant = payload.get("variant") or None
                if variant is not None and not isinstance(variant, str):
                    raise ValueError("Выберите одно исполнение чертежа.")
                changes = check_process_changes(
                    payload.get("changes"), original, page
                )
                return self.run_process(
                    original, page, variant, changes, work_id
                )
            if action == "geometry":
                regions = payload.get("regions")
                if (
                    not isinstance(regions, list)
                    or not 1 <= len(regions) <= 6
                    or not all(
                        isinstance(item, str)
                        and re.fullmatch(r"pdf[0-9]{1,13}", item)
                        for item in regions
                    )
                ):
                    raise ValueError(
                        "Выберите от одной до шести областей PDF."
                    )
                return self.server.pdf_geometry(
                    original, page, list(dict.fromkeys(regions))
                )
            result = self.server.analyze(original, content_type, page)
            result.pop("image", None)
            return result
        finally:
            self.server.analysis_lock.release()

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
                if not isinstance(payload.get("fields"), dict):
                    raise ValueError("Проверьте параметры операции.")
                result = create_draft(
                    dimension,
                    self.server.catalog,
                    {
                        **payload["fields"],
                        "author": self.session.account.display_name[:120],
                    },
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
                result = self.run_process(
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
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    parser.add_argument(
        "--work-dir", type=Path, default=root / ".local" / "works"
    )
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
        auth_settings = AuthSettings.from_environment(
            settings.env_file or root / ".env", settings.port
        )
        origin = urlsplit(auth_settings.origin)
        if (
            origin.port or (443 if auth_settings.secure else 80)
        ) != settings.port:
            raise ValueError("Порт APP_ORIGIN должен совпадать с --port.")
        tls = None
        if auth_settings.secure:
            if not (settings.tls_cert and settings.tls_key):
                raise ValueError("Для HTTPS укажите --tls-cert и --tls-key.")
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(settings.tls_cert, settings.tls_key)
        elif settings.tls_cert or settings.tls_key:
            raise ValueError("Для сертификата TLS укажите HTTPS в APP_ORIGIN.")
        settings.work_store = WorkStore(settings.work_dir)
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
    with AnalysisServer(
        ("127.0.0.1", settings.port),
        settings,
        authentication=Authentication(auth_settings),
    ) as server:
        if tls:
            server.socket = tls.wrap_socket(
                server.socket, server_side=True, do_handshake_on_connect=False
            )
        print(f"EngineerHelper · {auth_settings.origin}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
