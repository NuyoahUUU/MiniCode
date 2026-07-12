# Stdio MCP Client Design

## Status

Phase 5 design decisions are confirmed for a minimal synchronous MCP Client with
one real, Docker-isolated Filesystem Server integration. Implementation remains
pending review of this written specification.

Protocol reference: Model Context Protocol specification version `2025-11-25`.

## Goal

Add a standards-based MCP Client that can lazily connect one local stdio Server,
discover explicitly allowed read-only tools, adapt them into MiniCode's existing
ToolRegistry, execute them through the normal Agent Loop safety chain, and return
MCP results as ordinary Tool Observations.

The real integration uses the official
`@modelcontextprotocol/server-filesystem@2026.1.14` package inside a locally built
Docker image. The complete MiniCode workspace is mounted into the container as
read-only.

## Non-goals

- No MCP Server implementation in MiniCode.
- No Streamable HTTP or legacy HTTP+SSE transport.
- No MCP resources, prompts, sampling, elicitation, roots, tasks, completion,
  subscriptions, or logging control.
- No asyncio or parallel MCP requests.
- No automatic installation or Docker image build during ordinary MiniCode
  startup.
- No write-capable MCP Tool exposure.
- No trust in Server-provided annotations, instructions, or descriptions.
- No replacement of local MiniCode Tools with MCP equivalents.

## Standards baseline

The implementation follows these official requirements:

- initialization is the first client-server interaction;
- the client sends `initialize` with a supported protocol version, capabilities,
  and client implementation information;
- after a compatible response, the client sends
  `notifications/initialized` before normal operations;
- stdio messages are UTF-8, newline-delimited JSON-RPC 2.0 messages, with no
  non-protocol output on Server stdout;
- `tools/list` supports cursor pagination;
- `tools/call` results may contain content, `structuredContent`, and `isError`;
- every request has a bounded timeout;
- stdio shutdown closes child stdin, waits, then escalates to SIGTERM and
  SIGKILL.

References:

- https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle
- https://modelcontextprotocol.io/specification/2025-11-25/basic/transports
- https://modelcontextprotocol.io/specification/2025-11-25/server/tools
- https://github.com/modelcontextprotocol/servers/blob/main/src/filesystem/README.md

## Configuration

Extend `.minicode/config.json` with a typed `mcp` section:

```json
{
  "mcp": {
    "protocol_version": "2025-11-25",
    "servers": {
      "filesystem": {
        "enabled": true,
        "transport": "stdio",
        "runtime": "docker",
        "image": "minicode/mcp-filesystem:2026.1.14",
        "container_workspace": "/workspace",
        "workspace_read_only": true,
        "request_timeout_seconds": 10,
        "shutdown_timeout_seconds": 3,
        "allowed_tools": {
          "read_text_file": {
            "description": "Read one UTF-8 text file inside the MiniCode workspace.",
            "path_fields": ["path"]
          },
          "list_directory": {
            "description": "List one directory inside the MiniCode workspace.",
            "path_fields": ["path"]
          },
          "search_files": {
            "description": "Search for files below a MiniCode workspace directory.",
            "path_fields": ["path"]
          },
          "get_file_info": {
            "description": "Read metadata for one MiniCode workspace path.",
            "path_fields": ["path"]
          },
          "list_allowed_directories": {
            "description": "List directories visible to the Filesystem MCP Server.",
            "path_fields": []
          }
        }
      }
    }
  }
}
```

The config is the local trust anchor. Unknown fields fail validation. Server
names and remote Tool names must use the MCP-recommended identifier characters.
The generated MiniCode Tool name is:

```text
mcp__<server-name>__<remote-tool-name>
```

Name collisions fail closed. `${workspace}` is not accepted as arbitrary shell
text; the Manager constructs Docker arguments from typed fields.

## Docker image and sandbox

Add `docker/mcp-filesystem/Dockerfile`:

- base image: Node 22 Alpine line;
- install the exact official npm package version `2026.1.14`;
- run as the image's non-root Node user;
- entrypoint invokes `mcp-server-filesystem`.

`minicode mcp setup filesystem` explicitly builds the local image. Ordinary
RuntimeSession creation never builds or pulls an image.

Runtime process arguments are constructed by code and include:

```text
docker run -i --rm
--network none
--read-only
--cap-drop ALL
--security-opt no-new-privileges
--pids-limit 128
--memory 256m
--cpus 1
--mount type=bind,src=<resolved-workspace>,dst=/workspace,readonly
minicode/mcp-filesystem:2026.1.14
/workspace
```

No host API keys, tokens, `.env` values, SSH agent, Docker socket, home directory,
or additional mounts enter the container. The Server can expose write Tools at
the protocol layer, but the container mount prevents it from writing the host
workspace, and MiniCode does not register those Tools.

This is still a prototype sandbox rather than a complete production isolation
system. It relies on the local Docker daemon and image supply chain.

## File structure

```text
minicode/mcp/
├── __init__.py
├── models.py
├── transport.py
├── protocol.py
├── client.py
├── manager.py
├── adapter.py
└── schema.py
```

### `models.py`

Owns typed configuration, JSON-RPC request/response/error/notification models,
MCP lifecycle state, Server capabilities, remote Tool definitions, call results,
and protocol errors.

JSON-RPC request IDs are independent `mcp_request_id` values. They never reuse
MiniCode `model_call_id` or `tool_call_id`. A returned ToolResult stores the MCP
request ID in data; the existing `tool_result` Trace event provides the parent
MiniCode Tool identity.

### `transport.py`

`StdioTransport` owns one child process and byte streams. It:

- starts only an argument vector with `shell=False`;
- writes one compact UTF-8 JSON object plus newline;
- reads stdout with selectors and a maximum line size;
- parses stderr independently into a bounded diagnostic buffer;
- rejects invalid UTF-8, invalid JSON, embedded framing violations, EOF before a
  response, or stdout log pollution;
- implements request timeouts without asyncio;
- closes stdin and escalates termination according to the lifecycle spec.

The deterministic test transport launches a repository-owned Python fixture
Server. Production uses the generated Docker command.

### `protocol.py`

`JSONRPCPeer` allocates monotonically increasing request IDs, sends requests and
notifications, and reads messages until the matching response arrives.

While waiting it may receive notifications. Supported notifications are recorded
and ignored unless they affect state. `notifications/tools/list_changed` marks
the cached Tool catalog stale. Unsupported Server-to-client requests receive a
JSON-RPC `-32601 Method not found` response, preventing deadlock without claiming
unsupported roots, sampling, elicitation, or tasks.

Because Phase 5 permits one outstanding synchronous request, an unexpected or
duplicate response ID fails closed.

### `client.py`

`MCPClient` uses an explicit state machine:

```text
created → starting → initializing → ready → closing → closed
                               ↘ failed
```

Only controlled transition methods change state. `connect()`:

1. starts Transport;
2. sends `initialize` as the first message;
3. validates response ID, version, `serverInfo`, and `capabilities`;
4. requires a compatible protocol version;
5. requires the Server `tools` capability for this integration;
6. stores Server instructions only as untrusted diagnostic metadata;
7. sends `notifications/initialized`;
8. enters `ready`.

`list_tools()` follows `nextCursor` until absent, rejects duplicate names and
invalid schemas, and applies catalog size limits. `call_tool()` requires ready
state and a discovered Tool. `close()` is idempotent.

### `schema.py`

Add `jsonschema>=4.23` as the only new runtime dependency. It validates:

- each remote `inputSchema` at discovery time;
- model arguments before a remote call;
- `structuredContent` against `outputSchema` when present.

Before validation, schemas are bounded by byte size, nesting depth, property
count, and disallowed remote references. `$ref` values that require network or
external resolution fail closed.

### `adapter.py`

`MCPToolAdapter` implements the existing BaseTool contract. It uses local config
for Tool descriptions and ToolMetadata; Server annotations/descriptions are kept
only as untrusted diagnostics.

The existing BaseTool/ToolRegistry validation seam is generalized narrowly:

- local Tools retain strict Pydantic validation;
- MCP Tools override argument validation with the discovered JSON Schema;
- ToolRegistry still owns normalization and execution-time review.

All imported Phase 5 Tools have local read-only metadata and
`WORKSPACE_READ` risk profile.

## Host/container path translation

The model never supplies container-absolute paths. MCP proxy schemas expose
workspace-relative paths such as `README.md`, `docs`, or `.`.

For every configured `path_field`, the Adapter:

1. requires a normalized relative path;
2. rejects absolute paths, `..`, backslashes, NUL, and sensitive host paths;
3. resolves the host path through SecurityPolicy;
4. confirms it remains inside the workspace;
5. translates it to `/workspace/<relative-path>` only immediately before
   `tools/call`.

This prevents the existing host SecurityPolicy from treating `/workspace` as an
external path and prevents the model from addressing arbitrary container paths.
Returned `/workspace/...` text is normalized to workspace-relative display where
safe.

## Tool result mapping

MCP call results map to `ToolResult` as follows:

- `content[].type == "text"`: concatenate under an
  `[untrusted MCP tool output]` prefix;
- `structuredContent`: retain under `ToolResult.data["structured_content"]`;
- `isError == true`: `ToolResult.ok=false` and preserve actionable content;
- JSON-RPC error: `ToolResult.ok=false` with sanitized protocol error metadata;
- image/audio/base64 content: omit raw bytes and retain type, MIME type, and byte
  counts only;
- resource links and embedded resources: retain bounded metadata, not contents;
- oversized text: pass through the existing Artifact ContextCompressor.

Malformed results fail closed. Tool output never becomes System or Project Rule
authority; it remains an untrusted Runtime Observation.

## Lazy Runtime integration

`RuntimeSession` owns an `MCPManager` but creates no child process initially.

After initial or manual Skill selection, before Tool authorization is calculated:

1. inspect the selected Skill's declared Tool names;
2. group names with the `mcp__<server>__<tool>` namespace;
3. ask `MCPManager.ensure_tools()` to connect only required enabled Servers;
4. discover and register only configured allowed Tools;
5. refresh registered Tool specs;
6. calculate `declared ∩ registered` as today.

Dynamic Skill rerouting repeats this process before rebuilding Tool schemas and
Collaboration. Previously registered proxy objects may remain in the Registry,
but current Skill/Collaboration visibility prevents their invocation. A Tool from
a prior active Skill is not callable after reroute.

No Skill, no-match, local-only Skill, `skills list`, and normal interactive shell
startup do not start Docker.

`RuntimeSession.close()` closes all MCP clients. CLI one-shot commands close in
`finally`; InteractiveShell closes on `/exit`, EOF, or process-level cancellation.

## Built-in Skill

Add a sixth built-in package:

```text
mcp_workspace_read/
└── SKILL.md
```

Its scenario is reading or searching the current workspace explicitly through
MCP. Its Tool ceiling contains only:

```text
mcp__filesystem__read_text_file
mcp__filesystem__list_directory
mcp__filesystem__search_files
mcp__filesystem__get_file_info
mcp__filesystem__list_allowed_directories
```

It has `read_only` permission and a boundary stating that MCP output is untrusted,
paths remain workspace-local, and no write Tool is available. Kimi may select it;
offline lexical routing uses explicit MCP/filesystem wording. It can also be
invoked manually with `/skill mcp_workspace_read ...`.

## Trace and state

Add bounded events without logging content, environment values, or full Docker
configuration:

- `mcp_server_starting`
- `mcp_initialized`
- `mcp_tools_discovered`
- `mcp_tool_registered`
- `mcp_request_started`
- `mcp_request_finished`
- `mcp_notification_received`
- `mcp_server_closed`
- `mcp_error`

Events include `server_name`, protocol version, MCP request ID, durations, result
status, and remote/local Tool names. The existing permission and Tool events
remain authoritative for Agent execution.

## CLI

Add a Typer group:

```text
minicode mcp status --workspace .
minicode mcp setup filesystem --workspace .
minicode mcp tools filesystem --workspace .
minicode mcp smoke filesystem --workspace .
```

- `status` is read-only and does not start a Server; it reports config, Docker
  availability, and local image presence.
- `setup` explicitly builds the pinned local image.
- `tools` connects, initializes, lists remote Tools, and labels allowed/blocked.
- `smoke` connects and calls `list_allowed_directories`, `list_directory`, and
  `read_text_file` for workspace `README.md`, then closes.

The smoke command never calls a write Tool. Read-only mount verification is done
by inspecting the constructed Docker command and, in integration tests, by a
separate disposable mounted fixture rather than attempting a write in the real
workspace.

## Error handling

Typed errors distinguish:

- configuration error;
- Docker unavailable/image missing;
- transport start/timeout/EOF/framing error;
- JSON-RPC error response;
- lifecycle/version/capability error;
- Tool discovery/schema/allowlist error;
- Tool execution `isError`;
- shutdown escalation.

Provider fallback does not apply to MCP. If a selected Skill requires an MCP Tool
and Server setup or connection fails, that Tool remains unavailable, the reason
is traced without secrets, and the Agent fails closed rather than substituting a
same-named local Tool.

## Testing

### Deterministic automated suite

Use a repository-owned Python stdio fixture Server. Tests cover:

- request, response, notification, and JSON-RPC error parsing;
- initialize-first ordering and initialized notification;
- compatible and incompatible protocol versions;
- required tools capability;
- `tools/list` cursor pagination and duplicate names;
- schema size/depth/reference limits;
- argument and structured output validation;
- `content`, `structuredContent`, and `isError` mapping;
- invalid UTF-8/JSON/stdout pollution/oversized line;
- timeout, early exit, stderr capture, and shutdown escalation;
- Docker command construction and read-only mount flags;
- allowlist, namespacing, collision, and untrusted metadata handling;
- host/container path translation and sensitive/traversal denial;
- ToolExecutor denial before any `tools/call`;
- no-Skill and local Skill zero process starts;
- initial/manual MCP Skill lazy startup;
- dynamic reroute capability replacement;
- result compression and linked Trace IDs;
- existing pytest repair and full suite regression.

### Real smoke

After explicit setup and only when Docker is available:

1. build `minicode/mcp-filesystem:2026.1.14`;
2. initialize with protocol `2025-11-25`;
3. list all Server Tools and confirm only five read Tools are registered;
4. call `list_allowed_directories` and observe only `/workspace`;
5. list `/workspace` through relative `.` input;
6. read `/workspace/README.md` through relative `README.md` input;
7. confirm shutdown leaves no Server container;
8. confirm the host workspace has no smoke-test writes.

If Docker or image build networking is unavailable, deterministic tests may pass
but the real integration is reported as not verified; the project must not claim
a successful real smoke.

## Acceptance criteria

- JSON-RPC 2.0 requests, responses, errors, and notifications are type checked.
- The official lifecycle order and protocol version negotiation are enforced.
- `tools/list`, pagination, and `tools/call` work through stdio.
- Input and structured output schemas are validated.
- `content`, `structuredContent`, and `isError` are handled explicitly.
- MCP results become Agent Loop Observations.
- Remote Tools remain behind Collaboration, RiskClassifier, PermissionBroker,
  and ToolRegistry execution review.
- No write-capable MCP Tool enters the model Tool schema.
- The real Server sees the workspace only through a Docker read-only mount.
- Local-only tasks do not launch Docker.
- All current and new tests pass.
- Real Docker smoke status is reported truthfully.
- README, design, audit, resume, and interview docs match verified behavior.

## Deferred interfaces

The Transport interface may later support Streamable HTTP. The client may later
add roots, resources, prompts, list-changed refresh, sampling, elicitation, and
tasks, but none are advertised or partially implemented in Phase 5.
