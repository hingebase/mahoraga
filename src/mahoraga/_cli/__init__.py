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

__all__ = ["main"]

import contextlib
import importlib.metadata
import pathlib
import sys
import urllib.parse
from typing import Annotated, Any, cast
lazy from logging.config import _DictConfigArgs  # pyright: ignore[reportPrivateUsage]

import pydantic
import pydantic_core
import pydantic_settings
lazy import click
lazy import dask.config
lazy import jinja2

from mahoraga import _config
lazy from mahoraga import _asgi


def main() -> None:
    """CLI entry."""
    pydantic_settings.CliApp.run(
        _Main,
        cli_args=["--help"] if len(sys.argv) <= 1 else None,
    )


def _locate_source_directory(value: pathlib.Path) -> pathlib.Path:
    if value.is_dir():
        if not (value / "mahoraga.toml").is_file():
            error_type = "path_not_file"
            message = "No 'mahoraga.toml' in the directory"
            raise pydantic_core.PydanticCustomError(error_type, message)
        return value
    if value.name != "mahoraga.toml":
        message = "file name is not 'mahoraga.toml'"
        raise ValueError(message)
    return value.parent


# https://github.com/pydantic/pydantic-settings/blob/v2.16.0/pydantic_settings/sources/providers/cli.py#L1617-L1618
type Path = pydantic.DirectoryPath | pydantic.FilePath
_SourceDirectory = Annotated[
    Path,
    pydantic.AfterValidator(_locate_source_directory),
    pydantic.Field(
        description=(
            "Path to an existing `mahoraga.toml` file or its parent directory"
        ),
    ),
]
_TargetDirectory = Annotated[
    pydantic_settings.CliPositionalArg[pydantic.NewPath],
    pydantic.Field(description="Path to the new directory to be created"),
]


class _New(_config.Server, alias_generator=None):
    """Create a new directory structure for Mahoraga.

    The default configuration may not be suitable for you. A small
    subset of the options can be tuned via command line (see below),
    while the rest live in the `mahoraga.toml` file created by this
    command. Once you've done with that file, you don't need to run this
    command again to create another directory. For details, run
    `mahoraga import -h`.
    """

    root: _TargetDirectory

    def cli_cmd(self) -> None:
        cfg = _config.InMemoryConfig(server=self)
        cfg_file = _setup(cfg, self.root)
        click.echo(f"Done. Please edit {cfg_file} before starting the server.")


class _Import(_config.Address):
    """Create a new directory structure from existing configuration.

    Mahoraga directory structure is not relocatable. Use this command to
    move your configuration files to another location, either on the
    same machine or not.

    Mahoraga directory structure follows semantic versioning. Directory
    created by Mahoraga version X.Y.Z (X>=1) is guaranteed to work under
    any version >=X.Y.Z,<X+1. Once updated to an uncompatible version,
    you have to create a new directory via `mahoraga new` and migrate
    your data by hand.
    """

    source: pydantic_settings.CliPositionalArg[_SourceDirectory]
    destination: _TargetDirectory

    def cli_cmd(self) -> None:
        with contextlib.chdir(self.source):
            cfg = _config.TOMLConfig()
        cfg.server.host = self.host
        cfg.server.port = self.port
        cfg_file = _setup(cfg, self.destination)
        click.echo(f"Mahoraga root directory created at {cfg_file.parent}")


class _Run(pydantic.BaseModel, validate_default=True):
    """Start Mahoraga server.

    Before starting, make sure you've had all options in `mahoraga.toml`
    set properly. When the server is already running, changes in
    `mahoraga.toml` won't take effect until a restart.
    """

    root: _SourceDirectory = pathlib.Path()

    def cli_cmd(self) -> None:
        log_config: _DictConfigArgs = {
            "version": 1,
            "disable_existing_loggers": False,
        }
        with contextlib.chdir(self.root):
            match cfg := cast("dict[str, Any]", dask.config.config):
                case {
                    "distributed": {"logging-file-config": _, **ori} | {**ori},
                }:
                    ori["logging"] = log_config
                    cfg["distributed"] = ori
                case _:
                    cfg["distributed"] = {"logging": log_config}
            _asgi.run()


class _Version(pydantic.BaseModel):
    """Show Mahoraga version and exit."""

    def cli_cmd(self) -> None:
        del self
        version = importlib.metadata.version("mahoraga")
        click.echo(f"Mahoraga v{version}")


def _prog_name(arg0: str) -> str | None:
    return None if arg0.endswith("__main__.py") else arg0


def _setup(cfg: _config.InMemoryConfig, root: pathlib.Path) -> pathlib.Path:
    root.mkdir(parents=True)
    root = root.resolve(strict=True)
    for subdir in "channels", "log", "nginx", "repodata-cache":
        (root / subdir).mkdir()

    kwargs = cfg.model_dump()
    kwargs["server"]["root"] = root.as_posix()
    kwargs["unix"] = sys.platform.startswith(("darwin", "linux"))
    kwargs["upstream"]["python"] = [
        urllib.parse.unquote(str(url)) for url in kwargs["upstream"]["python"]
    ]

    env = jinja2.Environment(
        autoescape=True,
        loader=jinja2.PackageLoader(__name__, package_path=""),
    )
    cfg_file = root / "mahoraga.toml"
    for src, dst in [
        ("Caddyfile.jinja", root / "Caddyfile"),
        ("mahoraga.toml.jinja", cfg_file),
        ("mahoraga.conf.jinja", root / "nginx/mahoraga.conf"),
        ("nginx.conf.jinja", root / "nginx/nginx.conf"),
    ]:
        with dst.open("x", encoding="utf-8", newline="") as f:
            print(env.get_template(src).render(kwargs), file=f)
    return cfg_file


def _summary(docstring: str | None) -> str | None:
    return docstring.split(".", 1)[0] if docstring else None


class _Main(
    pydantic_settings.BaseSettings,
    cli_prog_name=_prog_name(sys.argv[0]),
    nested_model_default_partial_update=True,
    case_sensitive=True,
    cli_hide_none_type=True,
    cli_avoid_json=True,
    cli_enforce_required=True,
    cli_implicit_flags=True,
    cli_kebab_case=True,
):
    """Reverse proxy for Python mirrors."""

    new: Annotated[
        pydantic_settings.CliSubCommand[_New],
        pydantic.Field(description=_summary(_New.__doc__)),
    ]
    import_: Annotated[
        pydantic_settings.CliSubCommand[_Import],
        pydantic.Field(alias="import", description=_summary(_Import.__doc__)),
    ]
    run: Annotated[
        pydantic_settings.CliSubCommand[_Run],
        pydantic.Field(description=_summary(_Run.__doc__)),
    ]
    version: Annotated[
        pydantic_settings.CliSubCommand[_Version],
        pydantic.Field(description=_summary(_Version.__doc__)),
    ]

    def cli_cmd(self) -> None:
        pydantic_settings.CliApp.run_subcommand(self)
