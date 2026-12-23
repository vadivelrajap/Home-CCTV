"""Minimal, self-contained Flask-compatible micro-framework.

This is a *vendored fallback* used only when the real ``flask`` package is not
installed (e.g. offline CI sandboxes). On a properly provisioned Raspberry Pi
you should install genuine Flask (``pip install flask`` /
``apt install python3-flask``); because the real package ships as a proper
distribution it takes precedence in normal deployments, and this shim is never
imported.

Implemented surface (exactly what this project uses):

* ``Flask`` app object with ``route`` registration, ``errorhandler``,
  ``secret_key``/``config`` attributes and a blocking ``run()`` server.
* ``Blueprint`` collecting routes/error-handlers, registered via
  ``app.register_blueprint``.
* Request globals: ``request`` (proxy) with ``path``, ``method``, ``args``,
  ``authorization``.
* Responses: ``Response``, ``jsonify``, ``redirect``, ``send_file``, ``abort``.
* ``url_for`` for endpoint reversing (including ``static``).

Concurrency: requests are handled on threads (``ThreadingWSGIServer``) so the
MJPEG generator streams work. Not intended to be a general-purpose replacement
for Flask — only the subset above is guaranteed.
"""

from __future__ import annotations

import io
import json as _json
import mimetypes

# Some minimal/Python builds map .js to text/plain; guarantee correct types so
# the dashboard's CSS/JS always load with an executable/stylesheet MIME.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
import posixpath
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

__version__ = "0.0-vendored-shim"

__all__ = [
    "Flask", "Blueprint", "Response", "abort", "jsonify", "redirect",
    "request", "send_file", "url_for",
]


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------

class HTTPException(Exception):
    def __init__(self, code: int, description: str = ""):
        super().__init__(description or f"HTTP {code}")
        self.code = code
        self.description = description


_DEFAULT_REASONS = {
    400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
    404: "Not Found", 405: "Method Not Allowed", 500: "Internal Server Error",
    503: "Service Unavailable",
}


def abort(code: int, description: str = "") -> None:
    """Raise an HTTP exception handled by the app's error handlers."""
    raise HTTPException(code, description or _DEFAULT_REASONS.get(code, ""))


# --------------------------------------------------------------------------
# Request parsing & proxy
# --------------------------------------------------------------------------

class Authorization:
    def __init__(self, scheme: str, username: str = "", password: str = ""):
        self.type = scheme
        self.username = username
        self.password = password


class MultiDict:
    """Very small multi-value dict for query args (``.get`` with casting)."""

    def __init__(self, qs: str):
        self._pairs = urllib.parse.parse_qsl(qs, keep_blank_values=True)

    def get(self, key: str, default: Any = None, type: Optional[Callable] = None):
        for k, v in self._pairs:
            if k == key:
                if type is None:
                    return v
                try:
                    return type(v)
                except (ValueError, TypeError):
                    return default
        return default


class Request:
    def __init__(self, environ: Dict[str, Any]):
        self.environ = environ
        self.method = environ.get("REQUEST_METHOD", "GET").upper()
        self.path = environ.get("PATH_INFO", "/") or "/"
        self.query_string = environ.get("QUERY_STRING", "")
        self.args = MultiDict(self.query_string)
        self.headers = self._extract_headers(environ)
        self.remote_addr = environ.get("REMOTE_ADDR", "")
        self.authorization = self._parse_authorization()
        self.content_type = environ.get("CONTENT_TYPE", "")
        self._cached_body: Optional[bytes] = None

    # -- body accessors -----------------------------------------------------
    def get_data(self) -> bytes:
        """Return the raw request body (reads & caches the WSGI input once)."""
        if self._cached_body is None:
            try:
                length = int(self.environ.get("CONTENT_LENGTH") or 0)
            except (TypeError, ValueError):
                length = 0
            stream = self.environ.get("wsgi.input")
            self._cached_body = stream.read(length) if (stream and length > 0) else b""
        return self._cached_body

    def get_json(self, force: bool = False, silent: bool = False):
        """Parse the body as JSON (mirrors Flask's API subset we rely on)."""
        ct = (self.content_type or "").lower()
        if not force and "json" not in ct:
            if silent:
                return None
            raise HTTPException(400)
        try:
            import json as _json
            raw = self.get_data()
            if not raw:
                return None
            return _json.loads(raw.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 - mirror Flask's forgiving behaviour
            if silent:
                return None
            raise HTTPException(400)

    @staticmethod
    def _extract_headers(environ) -> Dict[str, str]:
        hdrs = {}
        for k, v in environ.items():
            if k.startswith("HTTP_"):
                hdrs[k[5:].replace("_", "-").title()] = v
        if "CONTENT_TYPE" in environ:
            hdrs["Content-Type"] = environ["CONTENT_TYPE"]
        return hdrs

    def _parse_authorization(self) -> Optional[Authorization]:
        raw = self.environ.get("HTTP_AUTHORIZATION", "")
        if not raw:
            return None
        try:
            scheme, _, token = raw.partition(" ")
            if scheme.lower() == "basic":
                import base64
                decoded = base64.b64decode(token).decode("utf-8", "replace")
                user, _, pw = decoded.partition(":")
                return Authorization("basic", user, pw)
            return Authorization(scheme.lower())
        except Exception:  # noqa: BLE001
            return None


import threading as _threading


class _ThreadLocalRequestProxy:
    def __init__(self):
        self._store = _threading.local()

    def bind(self, req: Request) -> None:
        self._store.req = req

    def unbind(self) -> None:
        self._store.req = None

    def _real(self) -> Request:
        req = getattr(self._store, "req", None)
        if req is None:
            raise RuntimeError("Accessed 'request' outside of a request context")
        return req

    def __getattr__(self, item):
        return getattr(self._real(), item)


request = _ThreadLocalRequestProxy()


# --------------------------------------------------------------------------
# Response
# --------------------------------------------------------------------------

_STATUS_TEXT = {
    200: "OK", 201: "Created", 204: "No Content", 301: "Moved Permanently",
    302: "Found", 304: "Not Modified", 400: "Bad Request", 401: "Unauthorized",
    403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
    500: "Internal Server Error", 503: "Service Unavailable",
}


class Response:
    def __init__(self, response: Any = b"", status: int = 200,
                 headers: Optional[Any] = None, mimetype: Optional[str] = None,
                 content_type: Optional[str] = None):
        self.status_code = status
        self.mimetype = mimetype
        self._explicit_ct = content_type
        self.default_mimetype = "text/html"
        self._direct_body: Optional[bytes] = None
        self.headers: Dict[str, str] = {}
        if headers:
            if isinstance(headers, dict):
                self.headers.update(headers)
            else:
                for k, v in headers:
                    self.headers[k] = v
        self.set_data(response)

    # -- body management ----------------------------------------------------
    @staticmethod
    def _is_stream(value: Any) -> bool:
        """Generators/iterators (but not concrete bodies) are streamed."""
        import types
        if isinstance(value, (str, bytes, bytearray, dict, list, tuple)):
            return False
        return isinstance(value, types.GeneratorType) or (
            hasattr(value, "__iter__") and not hasattr(value, "__len__"))

    def set_data(self, value: Any) -> None:
        if self._is_stream(value):
            self.response = value
            self._direct_body = None
        else:
            if isinstance(value, str):
                value = value.encode("utf-8")
            self._direct_body = bytes(value)
            self.response = [self._direct_body]

    @property
    def is_streamed(self) -> bool:
        return self._direct_body is None

    def get_data(self) -> bytes:
        if self._direct_body is not None:
            return self._direct_body
        return b"".join(chunk if isinstance(chunk, bytes) else chunk.encode()
                        for chunk in self.response)

    @property
    def content_type(self) -> str:
        if self._explicit_ct:
            return self._explicit_ct
        mt = self.mimetype or self.default_mimetype
        if mt.startswith("text/") or mt in ("application/json",):
            return f"{mt}; charset=utf-8"
        return mt

    def iter_encoded(self) -> Iterable[bytes]:
        for chunk in self.response:
            yield chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8")


def jsonify(*args, **kwargs) -> Response:
    """Serialize arguments to a JSON response (supports kwargs or single arg)."""
    if args and kwargs:
        raise TypeError("jsonify() accepts either args or kwargs, not both")
    data = kwargs if kwargs else (args[0] if len(args) == 1 else list(args))
    body = _json.dumps(data, ensure_ascii=False)
    resp = Response(body, mimetype="application/json")
    return resp


def redirect(location: str, code: int = 302) -> Response:
    resp = Response("", status=code)
    resp.headers["Location"] = location
    escaped = location.replace("&", "&amp;").replace("<", "&lt;")
    resp.set_data(f"<!doctype html><title>Redirecting...</title>"
                  f"<h1>Redirecting...</h1><p>You should be redirected to "
                  f'<a href="{escaped}">{escaped}</a>.</p>')
    return resp


def send_file(path_or_file, mimetype: Optional[str] = None,
              as_attachment: bool = False, download_name: Optional[str] = None,
              conditional: bool = False, **_ignored) -> Response:
    """Send a filesystem path or a binary file-like object."""
    if hasattr(path_or_file, "read"):
        data = path_or_file.read()
        guessed = mimetype or "application/octet-stream"
        name = download_name
    else:
        fs_path = str(path_or_file)
        with open(fs_path, "rb") as fh:
            data = fh.read()
        name = download_name or posixpath.basename(fs_path)
        guessed = mimetype or (mimetypes.guess_type(name)[0] or "application/octet-stream")
    resp = Response(data, mimetype=guessed)
    resp.headers["Content-Length"] = str(len(data))
    if as_attachment and name:
        resp.headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return resp


# --------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------

class _Rule:
    __slots__ = ("rule", "endpoint", "methods", "regex", "converters")

    def __init__(self, rule: str, endpoint: str, methods: Iterable[str]):
        import re
        self.rule = rule
        self.endpoint = endpoint
        self.methods = {m.upper() for m in methods} | {"HEAD", "OPTIONS"}
        pattern = "^"
        for seg in rule.strip("/").split("/"):
            pattern += "/"
            if seg.startswith("<") and seg.endswith(">"):
                spec = seg[1:-1]
                if ":" in spec:
                    conv, name = spec.split(":", 1)
                else:
                    conv, name = "string", spec
                if conv in ("int",):
                    rx = rf"(?P<{name}>\d+)"
                elif conv in ("float",):
                    rx = rf"(?P<{name}>[\d.]+)"
                elif conv in ("path",):
                    rx = rf"(?P<{name}>.+)"
                else:  # string
                    rx = rf"(?P<{name}>[^/]+)"
                pattern += rx
            else:
                pattern += re.escape(seg)
        pattern += "$"
        if rule == "/":
            pattern = r"^/$"
        self.regex = re.compile(pattern)

    def match(self, path: str) -> Optional[Dict[str, str]]:
        m = self.regex.match(path)
        return m.groupdict() if m else None


class Map:
    def __init__(self):
        self.rules: list[_Rule] = []

    def add(self, rule: str, endpoint: str, methods: Iterable[str]) -> None:
        self.rules.append(_Rule(rule, endpoint, methods))

    def match(self, path: str, method: str = "GET") -> Tuple[Optional[_Rule], Dict[str, str], bool]:
        """Returns (rule, kwargs, path_known). path_known distinguishes 404 vs 405.

        Prefers a rule whose path AND method both match; remembers if any rule
        matched the path (ignoring method) so the caller can raise 405 rather
        than 404 when only the method is wrong.
        """
        method = method.upper()
        path_known = False
        for rule in self.rules:
            kw = rule.match(path)
            if kw is None:
                continue
            path_known = True
            if method in rule.methods:
                return rule, kw, path_known
        return None, {}, path_known


# --------------------------------------------------------------------------
# Blueprint & Application
# --------------------------------------------------------------------------

class Blueprint:
    def __init__(self, name: str, import_name: str, url_prefix: str = ""):
        self.name = name
        self.import_name = import_name
        self.url_prefix = url_prefix.rstrip("/")
        self._rules: list[Tuple[str, str, Iterable[str], Callable]] = []
        self._error_handlers: Dict[Any, Callable] = {}

    def route(self, rule: str, methods: Optional[Iterable[str]] = None,
              endpoint: Optional[str] = None, **opts):
        methods = methods or ["GET"]

        def decorator(func: Callable) -> Callable:
            ep = endpoint or func.__name__
            self._rules.append((rule, ep, methods, func))
            return func
        return decorator

    def errorhandler(self, code_or_exception):
        def decorator(func: Callable) -> Callable:
            self._error_handlers[code_or_exception] = func
            return func
        return decorator

    # alias used by `@bp.app_errorhandler(...)`
    def app_errorhandler(self, code_or_exception):
        return self.errorhandler(code_or_exception)


class _EncodedIterator:
    """Wraps the byte-producing iterator and flags whether it is a stream.

    Plain generators can't carry attributes, so this thin wrapper lets the dev
    server distinguish an incremental (possibly endless) stream from a finite
    buffered body without consuming it.
    """

    def __init__(self, iterable, streamed: bool):
        self._it = iter(iterable)
        self._cctv_streamed = streamed

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def close(self):
        close = getattr(self._it, "close", None)
        if callable(close):
            close()


class Flask:
    def __init__(self, import_name: str, static_folder: Optional[str] = "static",
                 template_folder: Optional[str] = "templates", **_kw):
        self.import_name = import_name
        self.static_folder = static_folder
        self.template_folder = template_folder
        self.view_functions: Dict[str, Callable] = {}
        self.url_map = Map()
        self.config: Dict[str, Any] = {}
        self.secret_key: Optional[str] = None
        self._error_handlers: Dict[Any, Callable] = {}
        self._root_path = self._detect_root(import_name)
        if static_folder:
            # Mirror real Flask: serve /<static_url_path>/<filename>.
            self.add_url_rule("/static/<path:filename>", "static",
                              self._serve_static, ["GET"])

    # -- builtin static file hosting -----------------------------------------
    def _serve_static(self, filename: str) -> Response:
        import os
        base = os.path.realpath(os.path.join(self._root_path, self.static_folder))
        full = os.path.realpath(os.path.normpath(os.path.join(base, filename)))
        # confine to the static directory (block ../ traversal)
        if full != base and not full.startswith(base + os.sep):
            abort(404)
        if not os.path.isfile(full):
            abort(404)
        return send_file(full)

    @staticmethod
    def _detect_root(import_name: str) -> str:
        import os
        import sys
        mod = sys.modules.get(import_name)
        if mod is not None and getattr(mod, "__file__", None):
            return os.path.dirname(os.path.abspath(mod.__file__))
        return os.getcwd()

    # -- registration -------------------------------------------------------
    def route(self, rule: str, methods: Optional[Iterable[str]] = None,
              endpoint: Optional[str] = None, **opts):
        methods = methods or ["GET"]

        def decorator(func: Callable) -> Callable:
            self.add_url_rule(rule, endpoint or func.__name__, func, methods)
            return func
        return decorator

    def add_url_rule(self, rule: str, endpoint: str, view_func: Callable,
                     methods: Optional[Iterable[str]] = None) -> None:
        methods = methods or ["GET"]
        self.view_functions[endpoint] = view_func
        self.url_map.add(rule, endpoint, methods)

    def register_blueprint(self, bp: Blueprint, url_prefix: str = "") -> None:
        prefix = (url_prefix or bp.url_prefix or "").rstrip("/")
        for rule, ep, methods, func in bp._rules:
            full_ep = f"{bp.name}.{ep}"
            self.view_functions[full_ep] = func
            self.url_map.add(prefix + rule, full_ep, methods)
        for code, handler in bp._error_handlers.items():
            self._error_handlers[code] = handler

    def errorhandler(self, code_or_exception):
        def decorator(func: Callable) -> Callable:
            self._error_handlers[code_or_exception] = func
            return func
        return decorator

    # -- dispatch -----------------------------------------------------------
    def _dispatch(self, req: Request) -> Response:
        rule, kwargs, known = self.url_map.match(req.path, req.method)
        if rule is None:
            raise HTTPException(405 if known else 404)
        view = self.view_functions[rule.endpoint]
        rv = view(**kwargs)
        return self.make_response(rv)

    def make_response(self, rv: Any) -> Response:
        if isinstance(rv, Response):
            return rv
        if isinstance(rv, tuple):
            body, status = rv[0], rv[1]
            headers = rv[2] if len(rv) > 2 else None
            resp = self.make_response(body)
            resp.status_code = status
            if headers:
                resp.headers.update(headers)
            return resp
        if isinstance(rv, (dict, list)):
            return jsonify(rv)
        if isinstance(rv, (str, bytes)):
            return Response(rv)
        if hasattr(rv, "__iter__"):
            return Response(rv, mimetype="application/octet-stream")
        return Response(str(rv))

    def _handle_error(self, exc: Exception) -> Response:
        code = exc.code if isinstance(exc, HTTPException) else 500
        handler = (self._error_handlers.get(code)
                   or self._error_handlers.get(type(exc))
                   or self._error_handlers.get(HTTPException))
        if handler:
            try:
                return self.make_response(handler(exc))
            except Exception:  # noqa: BLE001
                pass
        if not isinstance(exc, HTTPException):
            traceback.print_exc()
        text = _STATUS_TEXT.get(code, "Error")
        desc = getattr(exc, "description", "") or text
        return Response(f"<!doctype html><title>{code} {text}</title>"
                        f"<h1>{text}</h1><p>{desc}</p>",
                        status=code)

    # -- WSGI ---------------------------------------------------------------
    def wsgi_app(self, environ, start_response):
        req = Request(environ)
        request.bind(req)
        try:
            try:
                resp = self._dispatch(req)
            except Exception as exc:  # noqa: BLE001
                resp = self._handle_error(exc)
        finally:
            request.unbind()

        status_line = f"{resp.status_code} {_STATUS_TEXT.get(resp.status_code, '')}".strip()
        headers = list(resp.headers.items())
        if not any(k.lower() == "content-type" for k, _ in headers):
            headers.append(("Content-Type", resp.content_type))
        start_response(status_line, headers)
        return _EncodedIterator(resp.iter_encoded(), resp.is_streamed)

    def __call__(self, environ, start_response):
        return self.wsgi_app(environ, start_response)

    # -- development server --------------------------------------------------
    def run(self, host: str = "127.0.0.1", port: int = 5000, debug: bool = False,
            threaded: bool = True, use_reloader: bool = False, **_kw) -> None:
        app = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # quieter logs
                pass

            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                environ = {
                    "REQUEST_METHOD": self.command,
                    "SCRIPT_NAME": "",
                    "PATH_INFO": urllib.parse.unquote(self.path.split("?", 1)[0]),
                    "QUERY_STRING": self.path.split("?", 1)[1] if "?" in self.path else "",
                    "SERVER_NAME": host,
                    "SERVER_PORT": str(port),
                    "REMOTE_ADDR": self.client_address[0],
                    "wsgi.input": io.BytesIO(body),
                    "wsgi.errors": None,
                }
                for hk, hv in self.headers.items():
                    key = "HTTP_" + hk.upper().replace("-", "_")
                    environ[key] = hv
                # Map entity headers to their canonical CGI names so Request
                # sees CONTENT_TYPE / CONTENT_LENGTH regardless of casing.
                if "Content-Type" in self.headers:
                    environ["CONTENT_TYPE"] = self.headers["Content-Type"]
                if "Content-Length" in self.headers:
                    environ["CONTENT_LENGTH"] = self.headers["Content-Length"]

                status_holder = {}
                headers_holder = {}

                def start_response(status, headers, exc_info=None):
                    status_holder["status"] = status
                    headers_holder["headers"] = headers

                # Peek at the response WITHOUT consuming a stream: wsgi_app
                # tags streamed bodies via a sentinel attribute on the iterator.
                result_iter = app.wsgi_app(environ, start_response)
                status_line = status_holder.get("status", "200 OK")
                code = int(status_line.split()[0])
                resp_headers = headers_holder.get("headers", [])
                streamed = getattr(result_iter, "_cctv_streamed", False)

                self.send_response(code)
                sent_len = False
                for k, v in resp_headers:
                    if k.lower() == "content-length":
                        sent_len = True
                    self.send_header(k, v)
                if not sent_len and not streamed:
                    # buffered body: compute length by draining once
                    body_chunks = list(result_iter)
                    self.send_header("Content-Length", str(sum(len(c) for c in body_chunks)))
                    result_iter = iter(body_chunks)
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for c in result_iter:
                        if c:
                            self.wfile.write(c)
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    close = getattr(result_iter, "close", None)
                    if callable(close):
                        close()

            do_GET = _serve
            do_POST = _serve
            do_PUT = _serve
            do_DELETE = _serve
            do_HEAD = _serve

        server = ThreadingHTTPServer((host, int(port)), Handler)
        server.daemon_threads = True
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


# --------------------------------------------------------------------------
# url_for
# --------------------------------------------------------------------------

_current_app: Optional[Flask] = None


def url_for(endpoint: str, **values) -> str:
    """Reverse a URL for an endpoint. Falls back to sensible defaults."""
    app = _current_app
    if endpoint == "static":
        filename = values.pop("filename", "")
        return f"/static/{filename}"
    if app is not None:
        for rule in app.url_map.rules:
            if rule.endpoint == endpoint:
                path = rule.rule
                for k, v in values.items():
                    path = path.replace(f"<{k}>", str(v)).replace(f"<string:{k}>", str(v))
                return path
    # best-effort fallback
    return "/" + endpoint.replace(".", "/", 1)


# Track the most recently constructed app so url_for can introspect routes.
_orig_init = Flask.__init__


def _patched_init(self, *a, **kw):
    global _current_app
    _orig_init(self, *a, **kw)
    _current_app = self


Flask.__init__ = _patched_init
