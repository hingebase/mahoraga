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

__all__ = ["InMemoryConfig", "TOMLConfig"]

import functools
import ipaddress
import itertools
import pathlib
from collections.abc import Iterable, Iterator, Sequence
from typing import Annotated, Literal, Self, override

import annotated_types as at
import pydantic
import pydantic_settings
import rattler.networking.fetch_repo_data
import rattler.platform

from mahoraga import _config


class _HttpUrl(pydantic.AnyUrl):
    _constraints = pydantic.UrlConstraints(
        max_length=1900,
        allowed_schemes=["http", "https"],
        host_required=True,
    )


class _Log(pydantic.BaseModel):
    level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    access: bool = True


class _CORS(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=lambda x: x.replace("_", "-"),
    )

    allow_origins: list[str] = []
    allow_methods: list[str] = ["GET"]
    allow_headers: list[str] = []
    allow_credentials: bool = False
    allow_origin_regex: str | None = None
    expose_headers: list[str] = []
    max_age: pydantic.NonNegativeInt = 600


_adapter = pydantic.TypeAdapter(list[_HttpUrl])


class _Conda(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=lambda x: x.replace("_", "-"),
    )

    default: list[_HttpUrl] = _adapter.validate_python([
        "https://conda.anaconda.org/",
    ])
    with_label: dict[str, str | list[_HttpUrl]] = {
        "nvidia": _adapter.validate_python([
            "https://mirrors.sustech.edu.cn/anaconda-extra/cloud/",
        ]),
    }
    without_label: dict[str, str | list[_HttpUrl]] = {
        "auto": _adapter.validate_python([
            "https://mirror.nju.edu.cn/anaconda/cloud/",
            "https://mirrors.hit.edu.cn/anaconda/cloud/",
            "https://mirrors.pku.edu.cn/anaconda/cloud/",
            "https://mirrors.sustech.edu.cn/anaconda/cloud/",
            "https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/",
            "https://mirrors.zju.edu.cn/anaconda/cloud/",
        ]),
        "biobakery": "auto",
        "bioconda": _adapter.validate_python([
            "https://mirror.nju.edu.cn/anaconda/cloud/",
            "https://mirrors.hit.edu.cn/anaconda/cloud/",
            "https://mirrors.pku.edu.cn/anaconda/cloud/",
            "https://mirrors.sustech.edu.cn/anaconda/cloud/",
            "https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/",
            "https://mirrors.zju.edu.cn/anaconda/cloud/",
            "https://prefix.dev/",
        ]),
        "c4aarch64": "auto",
        "caffe2": "auto",
        "conda-forge": "bioconda",
        "deepmodeling": "auto",
        "dglteam": "auto",
        "fastai": "auto",
        "fermi": "auto",
        "idaholab": "auto",
        "matsci": "auto",
        "menpo": "auto",
        "MindSpore": "auto",
        "mordred-descriptor": "auto",
        "msys2": "auto",
        "numba": "auto",
        "nvidia": _adapter.validate_python([
            "https://prefix.dev/",
        ]),
        "ohmeta": "auto",
        "omnia": "auto",
        "Paddle": "auto",
        "peterjc123": "auto",
        "plotly": "auto",
        "psi4": "auto",
        "pytorch": "bioconda",
        "pytorch-lts": "auto",
        "pytorch-test": "auto",
        "pytorch3d": "auto",
        "pyviz": "auto",
        "qiime2": "auto",
        "rapidsai": "bioconda",
        "rdkit": "auto",
        "robostack": "nvidia",
        "robostack-humble": "nvidia",
        "robostack-jazzy": "nvidia",
        "robostack-kilted": "nvidia",
        "robostack-noetic": "nvidia",
        "robostack-staging": "nvidia",
        "robotology": "nvidia",
        "simpleitk": "auto",
        "speleo3": "auto",
        "stackless": "auto",
        "ursky": "auto",
    }
    channel_alias: dict[str, _HttpUrl] = {}


class _PyPI(pydantic.BaseModel):
    html: list[_HttpUrl] = _adapter.validate_python([
        "https://mirror.nju.edu.cn/pypi/web/",
        "https://mirrors.aliyun.com/pypi/web/",
        "https://mirrors.cloud.tencent.com/pypi/",
        "https://mirrors.huaweicloud.com/repository/pypi/",
        "https://mirrors.pku.edu.cn/pypi/web/",
        "https://mirrors.sustech.edu.cn/pypi/web/",
        "https://mirrors.zju.edu.cn/pypi/web/",
    ])
    json_: Annotated[list[_HttpUrl], pydantic.Field(alias="json")] = (
        _adapter.validate_python([
            "https://mirror.nyist.edu.cn/pypi/",
            "https://mirrors.bfsu.edu.cn/pypi/web/",
            "https://mirrors.ha.edu.cn/pypi/",
            "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/",
            "https://mirrors.ustc.edu.cn/pypi/",
            "https://pypi.org/",
        ])
    )

    def all(self) -> Iterator[_HttpUrl]:
        return itertools.chain(self.html, self.json_)


class _Shard(pydantic.BaseModel):
    platforms: set[rattler.platform.SubdirLiteral]
    base: Annotated[str, pydantic.Field(pattern=r"^\.\./")] | None = None
    overrides: Annotated[str, pydantic.Field(pattern=r"^\.\./")] | None = None

    @pydantic.model_validator(mode="before")
    @classmethod
    def compat(cls, data: Iterable[str]) -> Iterable[str]:
        if isinstance(data, Sequence) and not isinstance(data, str):
            return {"platforms": data}
        return data

    @pydantic.model_validator(mode="after")
    def base_and_overrides_not_referencing_the_same_channel(self) -> Self:
        if self.base == self.overrides is not None:
            message = (
                "Invalid channel relations: "
                f"base == overrides == {self.base!r}"
            )
            raise ValueError(message)
        return self


class _Timeout(pydantic.BaseModel):
    connect: Annotated[pydantic.PositiveInt, at.Le(30)] = 15
    pool: Annotated[pydantic.PositiveInt, at.Le(30)] = 15
    read: Annotated[int, at.Ge(30), at.Le(300)] = 30


class _Uv(pydantic.BaseModel):
    latest: list[_HttpUrl] = _adapter.validate_python([
        "https://mirror.nyist.edu.cn/github-release/astral-sh/uv/LatestRelease/",
        "https://mirrors.ha.edu.cn/github-release/astral-sh/uv/LatestRelease/",
        "https://mirrors.ustc.edu.cn/github-release/astral-sh/uv/LatestRelease/",
        "https://mirrors.zju.edu.cn/github-release/astral-sh/uv/LatestRelease/",
        "https://github.com/astral-sh/uv/releases/latest/download/",
    ])
    tag: list[_HttpUrl] = _adapter.validate_python([
        "https://mirror.nyist.edu.cn/github-release/astral-sh/uv/",
        "https://mirrors.ha.edu.cn/github-release/astral-sh/uv/",
        "https://mirrors.sdu.edu.cn/github-release/astral-sh_uv/",
        "https://mirrors.ustc.edu.cn/github-release/astral-sh/uv/",
        "https://mirrors.zju.edu.cn/github-release/astral-sh/uv/",
        "https://github.com/astral-sh/uv/releases/download/",
        "https://releases.astral.sh/github/uv/releases/download/",
    ])


class _Upstream(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=lambda x: x.replace("_", "-"),
    )

    conda: _Conda = _Conda()
    pyodide: list[_HttpUrl] = _adapter.validate_python([
        "https://cdn.jsdelivr.net/",
        "https://fastly.jsdelivr.net/",
        "https://gcore.jsdelivr.net/",
        "https://originfastly.jsdelivr.net/",
        "https://quantil.jsdelivr.net/",
        "https://testingcf.jsdelivr.net/",
    ])
    pypi: _PyPI = _PyPI()
    python: list[_HttpUrl] = _adapter.validate_python([
        "https://cdn.npmmirror.com/binaries/python/{version}/{name}",
        "https://mirror.nju.edu.cn/python/{version}/{name}",
        "https://mirror.nyist.edu.cn/python/{version}/{name}",
        "https://mirrors.aliyun.com/python-release/windows/{name}",
        "https://mirrors.bfsu.edu.cn/python/{version}/{name}",
        "https://mirrors.ha.edu.cn/python/{version}/{name}",
        "https://mirrors.huaweicloud.com/python/{version}/{name}",
        "https://mirrors.tuna.tsinghua.edu.cn/python/{version}/{name}",
        "https://mirrors.ustc.edu.cn/python/{version}/{name}",
        "https://mirrors.zju.edu.cn/python/{version}/{name}",
        "https://www.python.org/ftp/python/{version}/{name}",
    ])
    python_build_standalone: list[_HttpUrl] = _adapter.validate_python([
        "https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone/",
        "https://mirrors.lzu.edu.cn/github-release/astral-sh/python-build-standalone/",
        "https://cdn.npmmirror.com/binaries/python-build-standalone/",
        "https://mirrors.ustc.edu.cn/github-release/astral-sh/python-build-standalone/",
        "https://mirrors.zju.edu.cn/github-release/astral-sh/python-build-standalone/",
        "https://github.com/astral-sh/python-build-standalone/releases/download/",
        "https://releases.astral.sh/github/python-build-standalone/releases/download/",
    ])
    uv: _Uv = _Uv()
    backup: dict[str, pydantic.NonNegativeInt] = {
        "anaconda.org": 0,
        "conda.anaconda.org": 0,
        "github.com": 0,
        "prefix.dev": 0,
        "pypi.org": 0,
        "releases.astral.sh": 0,
        "www.python.org": 0,
        "mirror.nyist.edu.cn": 0,
        "mirrors.bfsu.edu.cn": 0,
        "mirrors.ha.edu.cn": 0,
        "mirrors.tuna.tsinghua.edu.cn": 0,
    }
    timeout: _Timeout = _Timeout()

    @pydantic.field_validator("backup", mode="before")
    @classmethod
    def compat(cls, backup: Iterable[str]) -> Iterable[str]:
        if isinstance(backup, Sequence) and not isinstance(backup, str):
            return dict.fromkeys(backup, 0)
        return backup


class InMemoryConfig(pydantic_settings.BaseSettings):
    model_config = pydantic_settings.SettingsConfigDict(
        alias_generator=lambda x: x.replace("_", "-"),
    )

    server: _config.Server = _config.Server()
    log: _Log = _Log()
    shard: dict[str, _Shard] = {}
    cors: _CORS = _CORS()
    upstream: _Upstream = _Upstream()
    eager_task_execution: bool = False

    @functools.cached_property
    def rattler_client(self) -> rattler.Client:
        host = self.server.host
        if host.is_unspecified:
            host = ipaddress.IPv4Address("127.0.0.1")
        port = self.server.port
        mirrors = {
            "https://conda.anaconda.org/": [
                str(_HttpUrl(f"http://{host}:{port}/conda/")),
            ],
        }
        for k, v in self.upstream.conda.channel_alias.items():
            mirrors[str(_HttpUrl(f"{str(v).rstrip('/')}/{k}/"))] = [
                str(_HttpUrl(f"http://{host}:{port}/conda/{k}/")),
            ]
        return rattler.Client([rattler.networking.MirrorMiddleware(mirrors)])

    def rattler_gateway(
        self,
        cache_action: rattler.networking.fetch_repo_data.CacheAction,
    ) -> rattler.Gateway:
        return rattler.Gateway(
            pathlib.Path("repodata-cache"),
            rattler.SourceConfig(cache_action=cache_action),
            client=self.rattler_client,
        )

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[pydantic_settings.BaseSettings],
        init_settings: pydantic_settings.PydanticBaseSettingsSource,
        env_settings: pydantic_settings.PydanticBaseSettingsSource,
        dotenv_settings: pydantic_settings.PydanticBaseSettingsSource,
        file_secret_settings: pydantic_settings.PydanticBaseSettingsSource,
    ) -> tuple[pydantic_settings.PydanticBaseSettingsSource, ...]:
        return (
            pydantic_settings.TomlConfigSettingsSource(settings_cls),
            init_settings,
        )


class TOMLConfig(InMemoryConfig):
    model_config = pydantic_settings.SettingsConfigDict(
        toml_file="mahoraga.toml",
    )
