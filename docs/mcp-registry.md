# MCP Registry Integration

Turnstone integrates with the [official MCP Registry](https://registry.modelcontextprotocol.io) to let administrators discover and install MCP servers directly from the console admin panel.

## Overview

The MCP Registry is maintained by the [Agentic AI Foundation](https://www.linuxfoundation.org/press/linux-foundation-announces-the-formation-of-the-agentic-ai-foundation) (Linux Foundation) and serves as the canonical discovery layer for MCP servers. Turnstone queries its REST API (v0.1) for server metadata and provides a one-click install flow.

Three sources of MCP servers coexist in Turnstone:

| Source | Description |
|--------|-------------|
| **Config** | From `config.toml` or a JSON file. Can only be changed there. |
| **Manual** | Added in the settings or through the API. |
| **Registry** | Installed from the MCP Registry. Tracked by `registry_name`. |

## In the settings

Settings → Skills and MCP servers → MCP servers → "Find one" searches the registry. Anybody can put a server there and nobody has checked them, so look at the source first.

Each result has its description, how it runs (somewhere else, or as a program from npm or PyPI), its version and a link to its source. "Add" works in one of two ways:

- **At once**: a server that runs somewhere else and needs to know nothing.
- **With questions**: where it should run, if there is a choice, and the values it needs (keys, headers, parts of the address). Secret values are password fields. A program from npm or PyPI is downloaded and run on all nodes; the page says so before.

pebble then opens the page of the new server, which shows whether it connects. If there is a newer version than yours, the list says so; delete the server and add it again to get it.

"Add" takes exactly the version shown, or refuses when the registry no longer has it. Not offered are kinds pebble cannot run (such as `oci`), packages that do not talk over stdio, and packages that need arguments to start; the page says how many it left out. Add those by hand.

## Configuration

### Registry URL

By default, Turnstone queries `https://registry.modelcontextprotocol.io`. Override this for enterprise or private registries:

**In the server settings:**

Set `mcp.registry_url` to your registry's base URL.

**Via config.toml:**

```toml
[mcp]
registry_url = "https://registry.internal.example.com"
```

The resolution order is: database setting > config.toml > default.

## API Endpoints

Both endpoints require `admin.mcp` permission.

### Search

```
GET /v1/api/admin/mcp-registry/search?search=github&limit=20&cursor=...
```

Query parameters:

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `search` | string | `""` | Search query. Empty returns a browsable listing. |
| `limit` | integer | `20` | Results per page (max 100). |
| `cursor` | string | — | Opaque cursor from `next_cursor` for pagination. |

The response annotates each server with `installed`, `installed_server_id`, `installed_version`, and `update_available` by cross-referencing the `mcp_servers` table.

### Install

```
POST /v1/api/admin/mcp-registry/install
```

```json
{
  "registry_name": "io.example/mcp-server",
  "version": "1.2.0",
  "source": "remote",
  "index": 0,
  "name": "",
  "variables": {},
  "env": {"API_KEY": "sk-..."},
  "headers": {"Authorization": "Bearer ..."}
}
```

| Field | Required | Description |
|-------|----------|-------------|
| `registry_name` | Yes | Server name from registry search results. |
| `version` | No | Exactly this version; `404` if there is none. Empty: the latest. |
| `source` | Yes | `"remote"` (streamable-http) or `"package"` (npm/pypi). |
| `index` | No | Which remote or package entry to use (default `0`). |
| `name` | No | Custom server name. Auto-derived from registry name if empty. |
| `variables` | No | Values for URL template `{var}` placeholders. |
| `env` | No | Environment variable values for package servers. |
| `headers` | No | Header values for remote servers. |

On success, the server is created in the database and all cluster nodes are automatically reloaded. Returns the created `McpServerDetail`.

Errors: `400` (validation), `404` (not found in registry), `409` (already installed or name collision), `502` (registry unreachable).

## SDK

### Python

```python
from turnstone.sdk.console import TurnstoneConsole

with TurnstoneConsole("http://localhost:8081", token="...") as client:
    # Search
    results = client.search_mcp_registry(q="github", limit=10)
    for srv in results.servers:
        print(f"{srv.name} v{srv.version} - {srv.description}")

    # Install a remote server
    detail = client.install_from_registry(
        "io.example/mcp-server",
        "remote",
        headers={"Authorization": "Bearer sk-..."},
    )
    print(f"Installed: {detail.name}")
```

### TypeScript

```typescript
import { TurnstoneConsole } from "@pebble/sdk";

const client = new TurnstoneConsole({
  baseUrl: "http://localhost:8081",
  token: "...",
});

// Search
const results = await client.searchMcpRegistry({ q: "github", limit: 10 });
for (const srv of results.servers) {
  console.log(`${srv.name} v${srv.version} - ${srv.description}`);
}

// Install
const detail = await client.installFromRegistry({
  registry_name: "io.example/mcp-server",
  source: "remote",
  headers: { Authorization: "Bearer sk-..." },
});
```

## Storage

Registry-installed servers are stored in the existing `mcp_servers` table with three additional columns (migration 019):

| Column | Type | Description |
|--------|------|-------------|
| `registry_name` | TEXT (nullable, unique) | Reverse-DNS name from the registry (e.g. `io.example/mcp-server`). |
| `registry_version` | TEXT | Version at time of install. |
| `registry_meta` | TEXT (JSON) | Snapshot of description, title, website, icons for display. |

The partial unique index on `registry_name` prevents duplicate installs while allowing multiple non-registry servers with `NULL` registry_name.

## Package Type Support

| Registry Type | Transport | Command | Status |
|--------------|-----------|---------|--------|
| Remote (streamable-http) | `streamable-http` | — (URL-based) | Supported |
| `npm` | `stdio` | `npx -y @scope/package@version` | Supported |
| `pypi` | `stdio` | `uvx package==version` | Supported |
| `oci` | — | — | Not supported (no runtime available) |
| `nuget` | — | — | Not supported |
| `mcpb` | — | — | Not supported |

For `npm` and `pypi` packages, the corresponding runtime (`node`/`npx` or `python`/`uvx`) must be available on the cluster nodes. Connection failures due to missing runtimes appear in the per-node MCP status display.
