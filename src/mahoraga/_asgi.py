# Copyright 2025-2026 hingebase

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

#     http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied. See the License for the specific language governing
# permissions and limitations under the License.

__all__ = ["Config", "run"]

import asyncio
import contextlib
import functools
import importlib.metadata
import inspect
import io
import logging
import os
import pathlib
import ssl
import sys
from typing import Protocol, cast, no_type_check, override
lazy from collections.abc import AsyncGenerator, Callable
lazy from logging.config import _DictConfigArgs  # pyright: ignore[reportPrivateUsage]

import anysqlite
import certifi
import dask.config
import dask.system
import distributed
import fastapi.middleware.cors
import fastapi.openapi.docs
import fastapi.responses
import fastapi.staticfiles
import fastapi.templating
import filelock
import hishel._core._spec  # pyright: ignore[reportMissingTypeStubs]
import httpx2
import jinja2
import pooch_rattler
import rich.console
import uvicorn.config
import uvicorn.logging
lazy import granian.constants
lazy import granian.http
lazy import granian.log
lazy import granian.server.embed.asyncio
lazy import granian.utils.proxies
lazy from starlette.types import ASGIApp

from mahoraga import (
    _conda,
    _config,
    _core,
    _jsdelivr,
    _preload,
    _pypi,
    _python,
    _uv,
)

if sys.platform == "win32":
    import winloop as uvloop  # pyright: ignore[reportMissingImports]
else:
    import uvloop  # pyright: ignore[reportMissingImports]

URL_FOR = "{{ url_for('get_npm_file', package='swagger-ui-dist@5', path=%r) }}"


@filelock.FileLock("mahoraga.lock", timeout=0, thread_local=False)
def run() -> None:
    cfg = Config()
    log_level = cfg.log_level()
    log_config: _DictConfigArgs = {
        "version": 1,
        "formatters": {
            "default": {
                "format": "[%(asctime)s] %(levelname)-8s %(message)s",
                "datefmt": "%Y-%m-%d %X",
            },
        },
        "filters": {
            "distributed_scheduler": {
                "()": "mahoraga._preload.DistributedScheduler",
            },
            "granian_access": {
                "()": "mahoraga._preload.GranianAccess",
            },
            "hishel_core_spec": {
                "()": "mahoraga._preload.HishelCoreSpec",
            },
            "uvicorn_error": {
                "()": "mahoraga._preload.UvicornError",
                "level": log_level,
            },
        },
        "handlers": {
            "console_legacy": {
                "class": "logging.StreamHandler",
                "formatter": "default",
                "stream": "ext://sys.stdout",
            },
            "console_rich": {
                "class": "rich.logging.RichHandler",
                "log_time_format": "[%Y-%m-%d %X]",
            },
            "filesystem": {
                "class": "mahoraga._preload.RotatingFileHandler",
                "formatter": "default",
                "filename": "log/mahoraga.log",
                "maxBytes": 20000 * 81,  # lines * chars
                "backupCount": 10,
                "encoding": "utf-8",
            },
        },
        "loggers": {
            "distributed.scheduler": {
                "filters": ["distributed_scheduler"],
            },
            "granian.access": {
                "filters": ["granian_access"],
            },
            "hishel": {
                "level": "DEBUG",
            },
            "hishel.core.spec": {
                "filters": ["hishel_core_spec"],
            },
            "tornado.access": {
                "level": "CRITICAL",
                "propagate": False,
            },
            "uvicorn.access": {
                "level": "INFO",
            },
            "uvicorn.error": {
                "level": uvicorn.logging.TRACE_LOG_LEVEL,
                "filters": ["uvicorn_error"],
            },
        },
        "root": {
            "handlers": _root_handlers(),
            "level": log_level,
        },
        "disable_existing_loggers": False,
    }
    if cfg.server.is_uvicorn() or not cfg.log.access:
        del log_config["loggers"]["granian.access"]
    if cfg.server.is_granian() or not cfg.log.access:
        del log_config["loggers"]["uvicorn.access"]
    if cfg.server.is_granian() or log_level > logging.INFO:
        del log_config["loggers"]["uvicorn.error"]
    cfg.run(cast("dict[str, object]", log_config))


class Config(_config.TOMLConfig):
    @contextlib.asynccontextmanager
    async def lifespan(
        self,
        _: fastapi.FastAPI,
    ) -> AsyncGenerator[_core.Context]:
        # Discard all Dask environment variables which have been read
        # into the global config
        for name in [name for name in os.environ if name.startswith("DASK_")]:
            del os.environ[name]

        # Configure subprocess logging before importing `distributed`
        log_config: _DictConfigArgs = {
            "version": 1,
            "formatters": {
                "plain": {
                    "format": "%(message)s",
                },
            },
            "filters": {
                "distributed_worker": {
                    "()": "mahoraga._preload.DistributedWorker",
                },
            },
            "handlers": {
                "default": {
                    "class": "mahoraga._preload.HTTPHandler",
                    "formatter": "plain",
                    "host": "127.0.0.1:8787",
                    "url": "/log",
                },
            },
            "loggers": {
                "distributed.worker": {
                    "filters": ["distributed_worker"],
                },
            },
            "root": {
                "handlers": ["default"],
                "level": self.log_level(),
            },
            "disable_existing_loggers": False,
        }
        os.environ["DASK_INTERNAL_INHERIT_CONFIG"] = dask.config.serialize(
            {"distributed": {"logging": log_config}},
        )

        # FastAPI has not launched yet, collect worker logs with Tornado
        dask.config.set({
            "distributed.scheduler.http.routes": ["mahoraga._preload"],
        })
        timeout = self.upstream.timeout
        version = importlib.metadata.version("mahoraga")
        async with distributed.LocalCluster(
            n_workers=min(
                sum(len(channel.platforms) for channel in self.shard.values()),
                dask.system.CPU_COUNT or 1,
            ),
            threads_per_worker=1,
            dashboard_address=cast("str", None),
            asynchronous=True,
            preload="mahoraga._preload",
            preload_argv=["--log-level", self.log.level],
        ) as cluster, distributed.Client(
            cluster,
            asynchronous=True,
        ) as dask_client, _core.AsyncClient(
            headers={"User-Agent": f"mahoraga/{version}"},
            timeout=httpx2.Timeout(
                connect=timeout.connect,
                pool=timeout.pool,
                read=timeout.read,
                # Disable the write timeout since there would be no
                # equivalent in #73
                write=None,
            ),
            follow_redirects=False,
            limits=httpx2.Limits(
                max_connections=self.server.limit_concurrency,
                keepalive_expiry=self.server.keep_alive,
            ),
            rfc=True,
            storage=hishel.AsyncSqliteStorage(
                connection=await anysqlite.connect(":memory:"),
                default_ttl=600.,
            ),
            verify=ssl.create_default_context(cafile=certifi.where()),
        ) as httpx_client:
            yield {
                "config": self,
                "dask_client": dask_client,
                "downloader": pooch_rattler.Downloader(),
                "futures": set(),
                "gateway_offline": self.rattler_gateway("force-cache-only"),
                "gateway_online": self.rattler_gateway("cache-or-fetch"),
                "httpx_client": httpx_client,
                "locks": _core.WeakValueDictionary(),
                "statistics": _core.Statistics(
                    backup_servers=self.upstream.backup,
                ),
            }

    def log_level(self) -> int:
        return uvicorn.config.LOG_LEVELS[self.log.level]

    @no_type_check
    def loop_factory(self) -> asyncio.AbstractEventLoop:
        loop = uvloop.new_event_loop()
        if self.eager_task_execution:
            loop.set_task_factory(asyncio.eager_task_factory)
        return loop

    def run(self, log_config: dict[str, object]) -> None:
        started = False
        static_files = fastapi.staticfiles.StaticFiles(
            packages=[("mahoraga", "_static")],
        )
        if self.server.is_uvicorn():
            class UvicornServer(uvicorn.Server):
                @override
                async def main_loop(self) -> None:
                    nonlocal started
                    started = True
                    _split_repo(self.lifespan)
                    await super().main_loop()

            cfg = uvicorn.Config(
                app=functools.partial(_make_app, self, static_files),
                host=str(self.server.host),
                port=self.server.port,
                loop="none",
                log_config=log_config,
                access_log=self.log.access,
                forwarded_allow_ips="127.0.0.1",
                limit_concurrency=self.server.limit_concurrency,
                backlog=self.server.backlog,
                timeout_keep_alive=self.server.keep_alive,
                timeout_graceful_shutdown=self.server.workers_kill_timeout(),
                factory=True,
            )
            server = UvicornServer(cfg)
        else:
            class Filter(logging.Filter):
                @override
                def filter(self, record: logging.LogRecord) -> bool:
                    if record.msg == "Started worker-1":
                        nonlocal started
                        started = True
                        asyncio.get_running_loop().call_soon(
                            logging.getLogger("_granian.serve").removeFilter,
                            self,
                        )
                        _granian_lifespan()
                    return True

            middleware = cast(
                "Callable[[ASGIApp], ASGIApp]",
                granian.utils.proxies.wrap_asgi_with_proxy_headers,
            )
            server = granian.server.embed.asyncio.Server(
                target=lambda: middleware(_make_app(self)),
                address=str(self.server.host),
                port=self.server.port,
                interface=granian.constants.Interfaces.ASGI,
                runtime_threads=dask.system.CPU_COUNT or 1,
                http=granian.constants.HTTPModes.http1,
                backlog=self.server.backlog,
                backpressure=self.server.limit_concurrency,
                http1_settings=granian.http.HTTP1Settings(
                    header_read_timeout=60000,
                ),
                log_level=granian.log.LogLevels.notset,
                log_dictconfig=log_config,
                log_access=self.log.access,
                log_access_format=(
                    '%(addr)s - "%(method)s %(path)s %(protocol)s" %(status)d'
                ),
                factory=True,
                static_path_mount=list(
                    map(pathlib.Path, static_files.all_directories),
                ),
            )
            server.workers_kill_timeout = self.server.workers_kill_timeout()
            logging.getLogger("_granian.serve").addFilter(Filter())
        _preload.configure_logging_extra(self.log_level())
        try:
            asyncio.run(
                server.serve(),
                debug=self.log.level == "debug",
                loop_factory=self.loop_factory,
            )
        except KeyboardInterrupt:
            pass
        except SystemExit:
            if started:
                raise
            sys.exit(3)
        except BaseException as e:
            logging.getLogger("mahoraga").critical("ERROR", exc_info=e)
            raise SystemExit(started) from e


class _JSONResponse(fastapi.responses.JSONResponse):
    media_type = None


class _Lifespan(Protocol):
    state: _core.Context


async def _context(request: fastapi.Request) -> None:  # ruff: ignore[unused-async]
    _core.context.set(cast("_core.Context", request.scope["state"]))


def _granian_lifespan() -> None:
    if frame := inspect.currentframe():
        while frame := frame.f_back:
            if lifespan := frame.f_locals.get("lifespan_handler"):
                _split_repo(lifespan)
                return
    _core.unreachable()


def _root_handlers() -> list[str]:
    handlers = ["filesystem"]
    if isinstance(sys.stdout, io.TextIOBase) and sys.stdout.isatty():
        if rich.console.detect_legacy_windows():
            handlers.append("console_legacy")
        else:
            handlers.append("console_rich")
    return handlers


def _make_app(
    cfg: Config,
    static_files: fastapi.staticfiles.StaticFiles | None = None,
) -> fastapi.FastAPI:
    meta = importlib.metadata.metadata("mahoraga")
    contact = None
    if urls := meta.get_all("Project-URL"):
        for value in cast("list[str]", urls):
            if value.startswith("Issue Tracker, "):
                name, url = value.split(", ")
                contact = {"name": name, "url": url}
    app = fastapi.FastAPI(
        debug=cfg.log.level == "debug",
        title="Mahoraga",
        summary=meta["Summary"],
        version=meta["Version"],
        dependencies=[fastapi.Depends(_context)],
        default_response_class=_JSONResponse,
        docs_url=None,
        redoc_url=None,
        lifespan=cfg.lifespan,
        contact=contact,
        license_info={
            "name": "License",
            "identifier": meta["License-Expression"],
        },
    )
    app.add_middleware(
        fastapi.middleware.cors.CORSMiddleware,
        allow_origins=cfg.cors.allow_origins,
        allow_methods=cfg.cors.allow_methods,
        allow_headers=cfg.cors.allow_headers,
        allow_credentials=cfg.cors.allow_credentials,
        allow_origin_regex=cfg.cors.allow_origin_regex,
        expose_headers=cfg.cors.expose_headers,
        max_age=cfg.cors.max_age,
    )
    app.include_router(_conda.router, prefix="/conda", tags=["conda"])
    app.include_router(
        _conda.parselmouth,
        prefix="/parselmouth",
        tags=["conda"],
    )
    app.include_router(_jsdelivr.npm, prefix="/npm", tags=["pyodide"])
    app.include_router(_jsdelivr.pyodide, prefix="/pyodide", tags=["pyodide"])
    app.include_router(_pypi.router, prefix="/pypi", tags=["pypi"])
    app.include_router(_python.router, tags=["python"])
    app.include_router(
        _uv.router,  # Must be included after python
        prefix="/uv",
        tags=["uv"],
    )
    if static_files:
        app.mount("/static", static_files, name="static")

    res = fastapi.openapi.docs.get_swagger_ui_html(
        openapi_url="{{ url_for('openapi') }}",
        title=app.title,
        swagger_js_url=URL_FOR % "swagger-ui-bundle.js",
        swagger_css_url=URL_FOR % "swagger-ui.css",
        swagger_favicon_url="https://hingebase.github.io/mahoraga/assets/images/favicon.svg",
        oauth2_redirect_url=URL_FOR % "oauth2-redirect.html",
        init_oauth=app.swagger_ui_init_oauth,
        swagger_ui_parameters=app.swagger_ui_parameters,
    )
    env = jinja2.Environment(autoescape=True)
    template = env.from_string(str(res.body, res.charset))
    name = cast("str", template)
    templates = fastapi.templating.Jinja2Templates(env=env)

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui_html(
        request: fastapi.Request,
    ) -> fastapi.responses.HTMLResponse:
        return templates.TemplateResponse(request, name)

    del swagger_ui_html
    return app


def _split_repo(lifespan: _Lifespan) -> None:
    state = lifespan.state
    cfg = state["config"]
    if any(channel.platforms for channel in cfg.shard.values()):
        loop = asyncio.get_running_loop()
        loop.call_soon(
            _conda.split_repo,
            loop,
            cfg,
            state["dask_client"],
            state["futures"],
        )


hishel._core._spec.get_heuristic_freshness = (  # ruff: ignore[private-member-access]
    lambda response: 600  # ruff: ignore[unused-lambda-parameter]
)
