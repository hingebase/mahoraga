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

__all__ = [
    "fetch_repo_data",
    "load_matching_record",
    "prefix",
    "urls",
]

import asyncio
import itertools
import posixpath
lazy from collections.abc import (
    AsyncIterable,
    Callable,
    Coroutine,
    Mapping,
    Sequence,
)
lazy from typing import Any

import fastapi
import rattler.exceptions
import rattler.networking
import rattler.platform

from mahoraga import _config, _core


async def fetch_repo_data(
    channel: str,
    platform: rattler.platform.SubdirLiteral,
    cfg: _config.TOMLConfig | None = None,
    *,
    label: str | None = None,
) -> rattler.SparseRepoData:
    if not cfg:
        ctx = _core.context.get()
        cfg = ctx["config"]
    channels = _channels(channel, label, cfg)
    platforms = [rattler.Subdir(platform)]
    try:
        [repodata] = await rattler.fetch_repo_data(
            channels=channels,
            platforms=platforms,
            cache_path="repodata-cache",
            callback=None,
            client=cfg.rattler_client,
        )
    except rattler.exceptions.FetchRepoDataError:
        [repodata] = await rattler.fetch_repo_data(
            channels=channels,
            platforms=platforms,
            cache_path="repodata-cache",
            callback=None,
            fetch_options=_fetch_options,
        )
    return repodata


async def load_matching_record(
    channel: str,
    label: str | None,
    platform: rattler.platform.SubdirLiteral,
    spec: str,
    file_name: str,
) -> rattler.RepoDataRecord:
    ctx = _core.context.get()
    specs = [rattler.MatchSpec(spec, strict=True)]
    if file_name.endswith(".conda"):
        package_format_selection = rattler.PackageFormatSelection.ONLY_CONDA
    else:
        package_format_selection = rattler.PackageFormatSelection.ONLY_TAR_BZ2
    async for records in _load_records(
        _channels(channel, label, ctx["config"]),
        [rattler.Subdir(platform)],
        ctx["gateway_offline"],
        ctx["gateway_online"],
        lambda gateway, channels, platforms: gateway.query(
            channels,
            platforms,
            specs,
            recursive=False,
            channel_relations="disabled",
            package_format_selection=package_format_selection,
        ),
    ):
        for record in records:
            if record.file_name == file_name:
                return record
    raise fastapi.HTTPException(404)


def prefix(channel: str, cfg: _config.TOMLConfig | None = None) -> str:
    if not cfg:
        ctx = _core.context.get()
        cfg = ctx["config"]
    key = channel.split("/label/", maxsplit=1)[0]
    try:
        url = cfg.upstream.conda.channel_alias[key]
    except KeyError:
        return f"https://conda.anaconda.org/{channel}"
    return posixpath.join(str(url), channel)


def urls(
    channel: str,
    platform: rattler.platform.SubdirLiteral,
    name: str,
    label: str | None = None,
) -> list[str]:
    ctx = _core.context.get()
    cfg = ctx["config"].upstream.conda
    try:
        url = cfg.channel_alias[channel]
    except KeyError:
        if label:
            return [
                posixpath.join(
                    str(url),
                    channel, "label", label,
                    platform,
                    name,
                )
                for url in itertools.chain(
                    cfg.default,
                    _getitem(cfg.with_label, channel),
                )
            ]
        return [
            posixpath.join(str(url), channel, platform, name)
            for url in itertools.chain(
                cfg.default,
                _getitem(cfg.with_label, channel),
                _getitem(cfg.without_label, channel),
            )
        ]
    if label:
        return [
            posixpath.join(str(url), channel, "label", label, platform, name),
        ]
    return [posixpath.join(str(url), channel, platform, name)]


def _channels(
    channel: str,
    label: str | None,
    cfg: _config.TOMLConfig,
) -> list[rattler.Channel]:
    try:
        url = cfg.upstream.conda.channel_alias[channel]
    except KeyError:
        channel_configuration = None
    else:
        # Currently rattler.ChannelConfig.root_dir is unused
        channel_configuration = rattler.ChannelConfig(str(url))
    if label:
        channel = f"{channel}/label/{label}"
    return [rattler.Channel(channel, channel_configuration)]


def _getitem[T](mapping: Mapping[str, str | list[T]], key: str) -> Sequence[T]:
    seen = {key}
    value = mapping.get(key, ())
    while isinstance(value, str):
        if value in seen:
            raise RecursionError
        seen.add(value)
        value = mapping.get(value, ())
    return value


async def _load_records(
    channels: Sequence[rattler.Channel],
    platforms: Sequence[rattler.Subdir],
    gateway_offline: rattler.Gateway,
    gateway_online: rattler.Gateway,
    query: Callable[
        [rattler.Gateway, Sequence[rattler.Channel], Sequence[rattler.Subdir]],
        Coroutine[Any, Any, list[list[rattler.RepoDataRecord]]],
    ],
) -> AsyncIterable[Sequence[rattler.RepoDataRecord]]:
    message = "failed to persist temporary repodata.json file to "
    try:
        [records] = await query(gateway_offline, channels, platforms)
    except rattler.exceptions.GatewayError:
        pass
    else:
        yield records
    try:
        [records] = await query(gateway_online, channels, platforms)
    except rattler.exceptions.GatewayError as e:
        if not str(e).startswith(message):
            return
    else:
        yield records
        return
    await asyncio.to_thread(
        gateway_offline.clear_repodata_cache,
        channels[0],
        platforms,
        clear_disk=True,
    )
    try:
        [records] = await query(gateway_online, channels, platforms)
    except rattler.exceptions.GatewayError as e:
        if str(e).startswith(message):
            raise
    else:
        yield records


_fetch_options = rattler.networking.FetchRepoDataOptions(
    cache_action="force-cache-only",
)
