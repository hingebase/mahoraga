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

__all__ = ["Address", "Server"]

import ipaddress
from typing import Annotated, Literal

import annotated_types as at
import pydantic

_DASK_DASHBOARD = 8787


class Address(pydantic.BaseModel):
    host: Annotated[
        ipaddress.IPv4Address,
        pydantic.Field(description="The host to serve on"),
    ] = ipaddress.IPv4Address("127.0.0.1")
    port: Annotated[
        pydantic.PositiveInt,
        pydantic.Field(description="The TCP port to serve on"),
        at.Le(65535),
    ] = 3450

    @pydantic.field_validator("host")
    @classmethod
    def validate_host(
        cls,
        host: ipaddress.IPv4Address,
    ) -> ipaddress.IPv4Address:
        if host.is_multicast or host.is_reserved:
            message = "the address is reserved"
            raise ValueError(message)
        return host

    @pydantic.field_validator("port")
    @classmethod
    def validate_port(cls, port: int) -> int:
        if port == _DASK_DASHBOARD:
            message = "TCP port 8787 is occupied by Dask dashboard"
            raise ValueError(message)
        return port


class Server(Address):
    model_config = pydantic.ConfigDict(
        alias_generator=lambda x: x.replace("_", "-"),
    )

    implementation: Annotated[
        Literal["granian", "uvicorn"],
        pydantic.Field(description="ASGI server implementation"),
    ] = "uvicorn"
    limit_concurrency: Annotated[
        int,
        pydantic.Field(
            description="Maximum number of simultaneous connections to allow",
            ge=2,
        ),
    ] = 512
    backlog: Annotated[
        int,
        pydantic.Field(
            description="Maximum number of pending connections to allow",
            ge=128,
        ),
    ] = 511
    keep_alive: Annotated[
        pydantic.PositiveInt,
        pydantic.Field(
            description=(
                "Time in seconds to wait before closing idle connections"
            ),
        ),
    ] = 5
    timeout_graceful_shutdown: Annotated[
        pydantic.NonNegativeInt,
        pydantic.Field(
            description="Time in seconds to wait before graceful shutdown",
        ),
    ] = 0

    def is_granian(self) -> bool:
        return self.implementation == "granian"

    def is_uvicorn(self) -> bool:
        return self.implementation == "uvicorn"

    def workers_kill_timeout(self) -> int | None:
        return self.timeout_graceful_shutdown or None
