# Potential

English · [中文](README_cn.md)

Potential is a programmable application container for Android. The application itself provides only a desktop environment, an embedded CPython runtime, and a standardized `ctx` capability interface. Features are deployed as extensions in the `plugins/` directory and can be installed, updated, or removed without recompiling the APK.

## Introduction

### Design

The host application is decoupled from user functionality. The host layer provides the runtime environment, system capability bridges, and the interface container. The extension layer carries all user functionality and is loaded dynamically by the Python kernel at runtime. Each extension consists of a manifest file `manifest.json`, a logic entry point `main.py`, and an optional interface directory `web/`.

### Architecture

- **Host layer (Kotlin)**: provides the CPython runtime through Chaquopy and manages the WebView page stack, notifications, and system permissions.
- **Kernel layer (Python)**: provides the local HTTP service, extension loading, manifest validation, the `ctx` capability interface, and shared modules for the bus, storage, repository, and themes.
- **Extension layer**: each extension is a standalone directory that calls host capabilities through `ctx` and builds its interface with HTML and JavaScript.

## Quick Start

### Installation

The project is built by GitHub Actions, and debug builds are published at [ci-latest](https://github.com/gptuser1/potential/releases/tag/ci-latest).

CI builds and local builds share the debug signing key stored in the repository, so an overwrite install preserves existing application data. Extensions can be obtained from the in-app "Extension repository" page.

### Building from Source

Requirements:

| Dependency | Required version |
| --- | --- |
| JDK | 17 |
| Android SDK | platform 34, build-tools 34.0.0 |
| Gradle | 8.7 (downloaded automatically by the wrapper) |
| CPython | 3.10 (build time only, used by Chaquopy to resolve pip dependencies) |

Build steps:

1. Configure the Android SDK path: write `sdk.dir` into `local.properties`, or set `ANDROID_HOME`.
2. If CPython 3.10 is not on the default path, specify the interpreter with `BUILD_PYTHON`.
3. Run the build command.

```bash
echo "sdk.dir=$HOME/Android/Sdk" > local.properties
export BUILD_PYTHON=/path/to/python3.10
./gradlew assembleDebug
```

The output is at `app/build/outputs/apk/debug/app-debug.apk`.

When changes are limited to Python logic or front-end pages, the development server starts the kernel without building an APK:

```bash
python3 tools/dev_server.py
```

The development server uses a temporary directory by default and discards it on exit; use `--plugins` and `--data` to specify persistent directories. The kernel is available at `http://127.0.0.1:31000/`.

### Tests

Sandbox tests drive the kernel through `server.dispatch` and do not require an Android environment. Install the HTTP client dependency before running them:

```bash
python3 -m pip install requests
python3 tests/run.py
```

Suites live under `tests/runtime`, `tests/storage`, `tests/delivery` and `tests/ui`; pass a scope name (`python3 tests/run.py storage`) to run one group. All suites returning 0 indicates a successful run.

## License

No open-source license is currently specified for this project.
