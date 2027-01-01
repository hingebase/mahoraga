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

# /// script
# dependencies = [
#     "packaging >=26.3.0",
#     "platformdirs >=4.11.0,<=4.14.5",
#     "tomlkit >=0.15.2,<0.16.0",
# ]
# requires-python = ">=3.15,<3.16"
# ///

"""Configure uv, Pixi and other rattler-based tools.

For details, see https://hingebase.github.io/mahoraga/tutorial.html#uv
"""

import argparse
import os
import sys
from pathlib import Path

import tomlkit.items
from platformdirs import user_config_path
from platformdirs.windows import _KNOWN_FOLDER_GUIDS, get_win_folder_via_ctypes  # pyright: ignore[reportPrivateUsage]  # ruff: ignore[import-private-name]
lazy from pydantic import JsonValue

_KNOWN_FOLDER_GUIDS["CSIDL_PROFILE"] = "{5E6C858F-0E22-4760-9AFE-EA3317B67173}"
_PROXY_INDEX_NAME = "mahoraga-pypi"


def _main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "mahoraga_base_url",
        nargs="?",
        default="http://127.0.0.1:3450/",
        help="\b",
    )
    url: str = parser.parse_args().mahoraga_base_url
    mahoraga_base_url = url.rstrip("/")
    for config_file in _pixi_config_file(), _rattler_config_file():
        _update_rattler_config(config_file, mahoraga_base_url)
    _update_uv_config(mahoraga_base_url)


def _pixi_config_file() -> Path:
    # Pixi merges configurations from multiple locations.
    # We only need to touch the config file of the highest priority.
    # https://pixi.prefix.dev/latest/reference/pixi_configuration/
    if pixi_home := os.getenv("PIXI_HOME"):
        return Path(pixi_home, "config.toml")

    if sys.platform == "win32":
        # https://github.com/prefix-dev/pixi/blob/v0.80.0/crates/pixi_config/src/lib.rs#L219
        # https://docs.rs/dirs/latest/dirs/fn.home_dir.html
        home = Path(get_win_folder_via_ctypes("CSIDL_PROFILE"))
    else:
        home = Path.home()
    return home / ".pixi/config.toml"


def _rattler_config_file() -> Path:
    if rattler_home := os.getenv("RATTLER_HOME"):
        return Path(rattler_home, "config.toml")

    if sys.platform == "darwin":
        # `$XDG_CONFIG_HOME/rattler/config.toml` has lower priority than
        # `$HOME/Library/Application Support/rattler/config.toml`
        backup = os.environ.pop("XDG_CONFIG_HOME", None)
    else:
        backup = None
    try:
        return _user_config_path("rattler") / "config.toml"
    finally:
        if backup:
            os.environ["XDG_CONFIG_HOME"] = backup


def _update_rattler_config(config_file: Path, mahoraga_base_url: str) -> None:
    try:
        f = config_file.open("r+", encoding="utf-8")
    except OSError:
        data = {
            "mirrors": {
                "https://conda.anaconda.org/": [f"{mahoraga_base_url}/conda/"],
                "https://pypi.org/simple/": [
                    f"{mahoraga_base_url}/pypi/simple/",
                ],
                "https://files.pythonhosted.org/": [
                    f"{mahoraga_base_url}/pypi/",
                ],
                "https://raw.githubusercontent.com/prefix-dev/parselmouth/main/files/":
                    [f"{mahoraga_base_url}/parselmouth/compressed-v0/"],
                "https://conda-mapping.prefix.dev/": [
                    f"{mahoraga_base_url}/parselmouth/",
                ],
            },
        }
        config_file.parent.mkdir(parents=True, exist_ok=True)
        with config_file.open("w", encoding="utf-8") as f:
            tomlkit.dump(data, f)
    else:
        with f:
            doc = tomlkit.load(f)
            try:
                mirrors = doc["mirrors"]
            except KeyError:
                doc["mirrors"] = {
                    "https://conda.anaconda.org/": [
                        f"{mahoraga_base_url}/conda/",
                    ],
                    "https://pypi.org/simple/": [
                        f"{mahoraga_base_url}/pypi/simple/",
                    ],
                    "https://files.pythonhosted.org/": [
                        f"{mahoraga_base_url}/pypi/",
                    ],
                    "https://raw.githubusercontent.com/prefix-dev/parselmouth/main/files/":
                        [f"{mahoraga_base_url}/parselmouth/compressed-v0/"],
                    "https://conda-mapping.prefix.dev/": [
                        f"{mahoraga_base_url}/parselmouth/",
                    ],
                }
            else:
                _update_rattler_mirrors(mirrors, mahoraga_base_url)
            f.seek(0)
            tomlkit.dump(doc, f)
            f.truncate()


def _update_rattler_mirrors(
    mirrors: tomlkit.items.Table,
    mahoraga_base_url: str,
) -> None:
    # basedpyright fails to infer the type of `list(mirrors)`
    for k in list(iter(mirrors)):
        if k.startswith((
            "https://conda.anaconda.org",
            "https://pypi.org",
            "https://raw.githubusercontent.com/prefix-dev/parselmouth/main/files",
            "https://conda-mapping.prefix.dev",
        )):
            del mirrors[k]
    mirrors["https://conda.anaconda.org/"] = [f"{mahoraga_base_url}/conda/"]
    mirrors["https://pypi.org/simple/"] = [f"{mahoraga_base_url}/pypi/simple/"]
    mirrors["https://files.pythonhosted.org/"] = [f"{mahoraga_base_url}/pypi/"]
    mirrors[
        "https://raw.githubusercontent.com/prefix-dev/parselmouth/main/files/"
    ] = [f"{mahoraga_base_url}/parselmouth/compressed-v0/"]
    mirrors["https://conda-mapping.prefix.dev/"] = [
        f"{mahoraga_base_url}/parselmouth/",
    ]


def _update_uv_config(prefix: str) -> None:
    uv_config = _uv_config_file()
    try:
        f = uv_config.open("r+", encoding="utf-8")
    except OSError:
        data = {
            "preview-features": ["proxy-index"],
            "pyodide-install-mirror": f"{prefix}/pyodide",
            "python-downloads-json-url": f"{prefix}/uv/python-downloads.json",
            "python-install-mirror": f"{prefix}/python-build-standalone",
            "proxy-index": [
                {
                    "name": _PROXY_INDEX_NAME,
                    "url": f"{prefix}/pypi/simple/",
                    "artifact-base-url": f"{prefix}/pypi/packages/",
                    "proxy-for": "https://pypi.org/simple/",
                    "cache-control": {"files": "max-age=365000000, immutable"},
                },
            ],
        }
        uv_config.parent.mkdir(parents=True, exist_ok=True)
        with uv_config.open("w", encoding="utf-8") as f:
            tomlkit.dump(data, f)
        return
    with f:
        doc = tomlkit.load(f)
        _uv_preview_features(doc)
        doc["pyodide-install-mirror"] = f"{prefix}/pyodide"
        doc["python-downloads-json-url"] = f"{prefix}/uv/python-downloads.json"
        doc["python-install-mirror"] = f"{prefix}/python-build-standalone"
        try:
            indexes = doc["index"]
        except KeyError:
            pypi = "https://pypi.org/simple/"
        else:
            pypi = _update_uv_index(indexes, prefix)
        try:
            proxy_indexes = doc["proxy-index"]
        except KeyError:
            doc["proxy-index"] = [
                {
                    "name": _PROXY_INDEX_NAME,
                    "url": f"{prefix}/pypi/simple/",
                    "artifact-base-url": f"{prefix}/pypi/packages/",
                    "proxy-for": pypi,
                    "cache-control": {"files": "max-age=365000000, immutable"},
                },
            ]
        else:
            _update_uv_proxy_index(proxy_indexes, prefix, pypi)
        f.seek(0)
        tomlkit.dump(doc, f)
        f.truncate()


def _update_uv_index(indexes: list[JsonValue], mahoraga_base_url: str) -> str:
    prefix = f"{mahoraga_base_url}/"
    pypi = "https://pypi.org/simple/"
    for i, index in reversed(list(enumerate(indexes))):
        if not isinstance(index, dict):
            del indexes[i]
            continue
        name = index.get("name")
        if not (isinstance(name, str) and pypi != name != _PROXY_INDEX_NAME):
            del indexes[i]
            continue
        url = index.get("url")
        if not isinstance(url, str) or url.startswith(prefix):
            del indexes[i]
            continue
        default = index.get("default", False)
        if "https://pypi.org/simple" != url != "https://pypi.org/simple/":
            if default is not False:
                del index["default"]
        else:
            if default is not True:
                index["default"] = True
            if pypi == "https://pypi.org/simple/":
                pypi = name
            else:
                del indexes[i]
    return pypi


def _update_uv_proxy_index(
    indexes: list[JsonValue],
    mahoraga_base_url: str,
    pypi: str,
) -> None:
    prefix = f"{mahoraga_base_url}/"
    pypi_aliases = {
        pypi,
        "https://pypi.org/simple",
        "https://pypi.org/simple/",
    }
    for i, index in reversed(list(enumerate(indexes))):
        if not isinstance(index, dict):
            del indexes[i]
            continue
        name = index.get("name")
        if not (isinstance(name, str) and pypi != name != _PROXY_INDEX_NAME):
            del indexes[i]
            continue
        url = index.get("url")
        if not isinstance(url, str) or url.startswith(prefix):
            del indexes[i]
            continue
        artifact_base_url = index.get("artifact-base-url")
        if (
            not isinstance(artifact_base_url, str)
            or artifact_base_url.startswith(prefix)
        ):
            del indexes[i]
            continue
        proxy_for = index.get("proxy-for")
        if not isinstance(proxy_for, str) or proxy_for in pypi_aliases:
            del indexes[i]
    indexes.append({
        "name": _PROXY_INDEX_NAME,
        "url": f"{mahoraga_base_url}/pypi/simple/",
        "artifact-base-url": f"{mahoraga_base_url}/pypi/packages/",
        "proxy-for": pypi,
        "cache-control": {"files": "max-age=365000000, immutable"},
    })


def _user_config_path(appname: str) -> Path:
    return user_config_path(appname, appauthor=False, roaming=True)


def _uv_config_file() -> Path:
    # Ignore default locations if UV_CONFIG_FILE is present
    # https://docs.rs/uv/0.12.13/src/uv/lib.rs.html#312-321
    if config_file := os.getenv("UV_CONFIG_FILE"):
        return Path(config_file)

    # uv relys on `etcetera` when locating config files
    # https://docs.rs/uv-dirs/0.0.80/src/uv_dirs/lib.rs.html#116-120
    # Handle the differences between `etcetera` and `platformdirs` here
    match sys.platform:
        case "darwin":
            # https://docs.rs/etcetera/0.11.0/src/etcetera/base_strategy/xdg.rs.html#194-196
            if "XDG_CONFIG_HOME" not in os.environ:
                return Path.home() / ".config/uv/uv.toml"
        case "win32":
            # https://docs.rs/etcetera/0.11.0/src/etcetera/base_strategy/windows.rs.html#190-196
            if appdata := os.getenv("APPDATA"):
                return Path(appdata, "uv", "uv.toml")
        case _:
            pass

    return _user_config_path("uv") / "uv.toml"


def _uv_preview_features(doc: tomlkit.TOMLDocument) -> None:
    try:
        preview_features = doc["preview-features"]
    except KeyError:
        doc["preview-features"] = ["proxy-index"]
    else:
        if isinstance(preview_features, tomlkit.items.Array):
            if "proxy-index" not in preview_features:
                preview_features.append("proxy-index")  # pyright: ignore[reportUnknownMemberType]
        elif preview_features is not True:
            doc["preview-features"] = ["proxy-index"]


if __name__ == "__main__":
    _main()
