# Configuration

The bot is configured via `config.ini` in the project root (or the path given with `--config`). This page describes how configuration is organized and where to find command-specific options.

## config.ini structure

- **Sections** are named in square brackets, e.g. `[Bot]`, `[Connection]`, `[Path_Command]`.
- **Options** are `key = value` (or `key=value`). Comments start with `#` or `;`.
- **Paths** can be relative (to the directory containing the config file) or absolute. For Docker, use absolute paths under `/data/` (see [Docker deployment](docker.md)).

The main sections include:

| Section | Purpose |
|--------|---------|
| `[Bot]` | Bot name, database path, response toggles, command prefix |
| `[Connection]` | Serial, BLE, or TCP connection to the MeshCore device |
| `[Channels]` | Channels to monitor, DM behavior, optional channel keyword whitelist |
| `[Admin_ACL]` | Admin public keys and admin-only commands |
| `[Keywords]` | Keyword → response pairs |
| `[Weather]` | Units and settings shared by `wx` / `gwx` and Weather Service |
| `[Logging]` | Log file path and level |

## Firmware 1.14+ and multi-byte path prefix

MeshCore firmware 1.14 and later supports encoding routing paths with **2 or 3 bytes
per hop** (4 or 6 hex characters per node, e.g. `7e42` or `7e42a1`), replacing the
older 1-byte-per-hop format (2 hex characters, e.g. `7e`).

### What `prefix_bytes` actually controls

`prefix_bytes` in `[Bot]` sets the byte width the bot uses when **encoding its own
outgoing traffic** — channel messages, DM replies, adverts. It does not change how the
bot parses incoming messages; the firmware handles incoming path decoding based on how
the originating node encoded the packet.

The setting has two practical consequences for the mesh:

**Operator traceability.** When the bot sends traffic, the path embedded in each packet
uses the configured byte width per node. At 3 bytes, each node ID is 6 hex characters
— specific enough for a mesh operator to match unambiguously against a known repeater.
At 1 byte, every node collapses to a 2-character prefix that dozens of repeaters may
share, making it very difficult to trace where bot-originating traffic came from. This
is the primary reason the default is `3`: if the bot causes problems on the network,
operators need to be able to find it.

**Protocol-enforced hop ceiling.** The MeshCore path field has a fixed size. The byte
width determines how many hops can fit:

| `prefix_bytes` | Hex chars per hop | Example node ID | Max hops | Use case |
|----------------|-------------------|-----------------|----------|----------|
| `1`            | 2                 | `7e`            | ~48       | Not permitted — see below |
| `2`            | 4                 | `7e42`          | 32        | Only if mesh genuinely requires 32 hops |
| `3`            | 6                 | `7e42a1`        | 16        | Default — recommended for all 1.14+ meshes |

At 3 bytes per hop the firmware cannot encode more than 16 hops in a single path,
providing a hard ceiling on how far bot traffic can propagate regardless of any software
setting. At 2 bytes this rises to 32 hops; at 1 byte the ceiling is effectively
removed, which is why 1-byte paths are not permitted for bot operation.

### Setting `prefix_bytes`

```ini
[Bot]
# 3 bytes (default): 16-hop ceiling, full operator traceability. Requires firmware 1.14+.
# 2 bytes: 32-hop ceiling, reduced traceability. Only use if your mesh requires >16 hops.
# 1 byte: not permitted.
prefix_bytes = 3
```

If your mesh genuinely requires paths longer than 16 hops, `prefix_bytes = 2` is
acceptable. Do not go lower than `2`.

### Compatibility with pre-1.14 firmware

Multi-byte path encoding requires firmware 1.14 or later on the nodes carrying the
bot's traffic. Running an automated bot on a mesh that has not been updated is the
operator's responsibility to resolve — in the same way that you would not drive a car
on flat tires because it is more convenient than fixing them. The bot's defaults are
set for a well-maintained, current mesh, and operators should ensure their
infrastructure meets that baseline before deploying automated nodes.

---

## Channels section

`[Channels]` controls where the bot responds and how it behaves when sending:

- **`monitor_channels`** – Comma-separated channel names. The bot only responds to
  messages on these channels (and in DMs if enabled).
- **`respond_to_dms`** – If `true`, the bot responds to direct messages; if `false`,
  it ignores DMs.
- **`channel_keywords`** – Optional. When set (comma-separated command/keyword names),
  only those triggers are answered **in channels**; DMs always get all triggers. Use
  this to reduce channel traffic by making heavy triggers (e.g. `wx`, `satpass`,
  `joke`) DM-only. Leave empty or omit to allow all triggers in monitored channels.
  Per-command **`channels = `** (empty) in a command’s section also forces that command
  to be DM-only; see `config.ini.example` for examples (e.g. `[Joke_Command]`).

### Regional flood scope (`flood_scope`)

By default the bot scopes all outgoing channel messages to a **regional flood scope**
rather than issuing a network-wide flood. This is set in the `[Channels]` section:

```ini
[Channels]
flood_scope = robot
```

**What a flood scope does.** MeshCore firmware supports named regional scopes. When
a flood scope is set, the device’s radio only repeats the message within that scope
rather than propagating it across the entire mesh. For a bot that serves a local
community, this is the correct behaviour: responses stay regional and do not consume
bandwidth on distant parts of the network.

**What `robot` means.** The default value `robot` is a scope name. You should replace
it with the region name that your local MeshCore network administrators have configured
for your area. Common names look like `west`, `northeast`, `bc-lower-mainland`, or
whatever your regional operators have chosen. Ask your local MeshCore net control or
check the firmware configuration on your repeaters to find the correct name.

**How to find your region name.** Region names are configured in the MeshCore firmware
by whoever administers the repeaters in your area. Check:

- The firmware configuration on a local repeater you control.
- Your regional MeshCore group or mailing list.
- The MeshCore community Discord or forum for your area.

Once you know your region name, replace `robot` with it:

```ini
[Channels]
flood_scope = your-region-name
```

Leaving `flood_scope` blank or setting it to `*` or `0` causes the bot to send
**global floods** — every message it sends propagates to every node on the entire mesh.
This is almost never appropriate for a community bot. See [AGENTS.md](../AGENTS.md)
for the community context behind this default.

### Maximum response hop count (`max_response_hops`)

```ini
[Channels]
max_response_hops = 6
```

The bot ignores incoming messages that have already travelled through this many or more
repeater hops before arriving. A message that distant has already consumed significant
mesh bandwidth; sending a reply doubles that cost for a user who may be well outside
your bot’s intended service area.

**The default of `6`** covers the realistic range of a well-placed community bot.
You can raise this if your service area genuinely spans more hops (e.g. a regional
net covering a large geographic area). Lower it (e.g. `4` or `3`) on congested
networks or if your bot is intended only for close-range use.

**This check cannot be disabled.** The value must always be a positive integer. Setting
it to `0` or removing the key entirely does not turn off the check — the code enforces
a minimum of `1` and falls back to `6` if the key is absent. If you need to respond
to very long-path messages, raise the number; do not attempt to remove the limit.

Note that when `prefix_bytes = 3`, the bot's own outgoing traffic is independently
capped at 16 hops by the protocol — the path field cannot encode more. This limits
how far the bot's replies can propagate, regardless of this setting.

## Command and feature sections

Many commands and features have their own section. Options there control whether the command is enabled and how it behaves.

### Enabling and disabling commands

- **`enabled`** – Common option to turn a command or plugin on or off. Example:
  ```ini
  [Aurora_Command]
  enabled = true
  ```
- Commands without an `enabled` key are typically always available (subject to [Admin_ACL](https://github.com/agessaman/meshcore-bot/blob/main/README.md) for admin-only commands).

### Command-specific sections

Examples of sections that configure specific commands or features:

- **`[Path_Command]`** – Path decoding and repeater selection. See [Path Command](path-command-config.md) for all options.
- **`[Prefix_Command]`** – Prefix lookup, prefix best, range limits.
- **`[Weather]`** – Used by the `wx` / `gwx` commands and the Weather Service plugin (see [Weather Service](weather-service.md)).
- **`[Airplanes_Command]`** – Aircraft/ADS-B command (API URL, radius, limits).
- **`[Aurora_Command]`** – Aurora command (default coordinates).
- **`[Alert_Command]`** – Emergency alerts (agency IDs, etc.).
- **`[Sports_Command]`** – Sports scores (teams, leagues).
- **`[Joke_Command]`**, **`[DadJoke_Command]`** – Joke sources and options.

Full reference: see `config.ini.example` in the repository for every section and option, with inline comments.

## Data retention

Database tables (packet stream, stats, repeater data, mesh graph) are pruned automatically. Retention periods and defaults are described in **[Data retention](data-retention.md)**. The bot’s scheduler runs cleanup daily even when the standalone web viewer is not running.

## Path Command configuration

The Path command has many options (presets, proximity, graph validation, etc.). All are documented in:

**[Path Command](path-command-config.md)** – Presets, geographic and graph settings, and tuning.

## Service plugin configuration

Service plugins (Discord Bridge, Packet Capture, Map Uploader, Weather Service) each have their own section and are documented under [Service Plugins](service-plugins.md).

## Config validation

Before starting the bot, you can validate section names and path writability. See [Config validation](config-validation.md) for how to run `validate_config.py` or `meshcore_bot.py --validate-config`, and what is checked (required sections, typos like `[WebViewer]` → `[Web_Viewer]`, and writable paths).

## Reloading configuration

Some configuration can be reloaded without restarting the bot using the **`reload`** command (admin only). Radio/connection settings are not changed by reload; restart the bot for those.
