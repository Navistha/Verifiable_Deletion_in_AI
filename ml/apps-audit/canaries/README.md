# Synthetic markers

[ML 1 · Nehal](../../../docs/ml1/README.md) · [Interface or dependency](../../../docs/java1/three-apps-and-fides.md)

A seeded generator gives each synthetic user and document a unique marker. A write-once registry records them before anything is uploaded. Python 3.11 standard library only; macOS or Linux. Use any Python 3.11 or newer, or the [apps-audit environment](../README.md#python-environment).

**Create and check a registry**

From the repository root:

```
python3.11 ml/apps-audit/canaries/registry.py create --seed 20261223 --name w2-example
python3.11 ml/apps-audit/canaries/registry.py verify shared/ml1/canaries/w2-example.json
```

Observed on 23 Dec 2026:

```
Saved registry w2-example: 1 target, 1 retained, 1 negative control (seed 20261223, ml1-canary-v0)
path shared/ml1/canaries/w2-example.json
records_sha256 22631a4d7fb4c32ed35cde4cd3c2808fbb23b4919ffd1692e352e8911c0dd578
Markers are private: do not commit, paste or log them.

Registry w2-example is valid and reproducible: 1 target, 1 retained, 1 negative control (seed 20261223, ml1-canary-v0)
records_sha256 22631a4d7fb4c32ed35cde4cd3c2808fbb23b4919ffd1692e352e8911c0dd578
```

Options are `--targets`, `--retained` and `--negative-controls` (1 to 1000 each, default 1), `--name` (default `seed-<seed>`) and `--root` (default `shared/ml1/canaries/`, which Git ignores). The `w2-example` registry is a synthetic fixture, not a measured run.

| Exit | `create` | `verify` |
| --- | --- | --- |
| 0 | saved | valid and reproducible from its seed |
| 1 | | invalid, unreadable or not what the seed reproduces |
| 2 | refused, nothing written: bad input, name exists, collision, or a folder in the repository outside `shared/ml1/` | |
| 3 | not saved: write failure or folder lock busy for 10 s; no partial file is left | |
| 4 | published complete, but flushing the folder failed, so durability is unconfirmed. Run `verify` on the file before retrying and reuse it if it is valid | |

**Rules**

- Kinds: a `target` is planted, then deleted through the app. A `retained` canary is planted and kept. A retained canary missing after a deletion is potential over-deletion that needs investigation, because a scanner failure or an indexing problem can also explain a miss. A `negative_control` is reserved but never planted (`plant` is `false`), so any hit means the scan is contaminated. Upload code should take markers only from `load_plantable(path)`. It reads the saved file, refuses a registry that its seed does not reproduce, and never returns negative controls.
- Reuse one registry for native deletion, Fides and the bus. Each tool recreates the same baseline from it. Creating a second registry with an identifier or marker that is already in the folder is refused.
- A registry is never changed or overwritten. Later facts, such as vendor document IDs, belong in separate append-only records.
- Keep registries outside every folder that will be scanned, otherwise a scan finds its own markers.
- Markers are private. Commit and log only counts, `canary_id`s and `marker_sha256` values.
- This is an internal ML 1 format, not Contract 6. Once Contract 6 is agreed, map these fields to it rather than changing this file format.
- Use a different seed for each independent repeat. A second registry from the same seed collides and is refused.
- Why it is built this way, the alternatives considered and its known limits are recorded in [research log ML1-006](../../../docs/ml1/research-log.md).

**How canaries are derived**

Canary number `i` of a kind uses the name `ml1-canary-v0/seed=<seed>/<kind>/<i>/<part>`. The `canary_id`, `synthetic_user_id` and `synthetic_document_id` are version 5 UUIDs of that name, with parts `canary`, `user` and `document`. The UUIDs use the namespace `uuid5(NAMESPACE_DNS, "canaries.ml1.invalid")`. The marker is `ml1canary` followed by the first 32 hex digits of the SHA-256 of the name with part `marker`. Markers contain only lowercase letters and digits, with no spaces or punctuation. Whether a search index or embedding model keeps a marker as one token depends on its tokenizer, so check that in each app before relying on it. The same seed gives the same canaries on any machine. Asking for more canaries keeps the earlier ones unchanged.

**Registry file (`schema_version` 1)**

Top level: `format` (`ml1-canary-registry`), `schema_version`, `generator` (`ml1-canary-v0`), `name`, `seed`, `counts`, `created_at` (UTC), `records_sha256` and `records`. Each record has `canary_id`, `kind`, `index`, `synthetic_user_id`, `synthetic_document_id`, `marker`, `marker_sha256` and `plant`. `records_sha256` is the SHA-256 of the records as compact JSON with sorted keys. It excludes `created_at`, so the same seed always gives the same value.

Saving takes a lock on the folder, checks for collisions, writes to a temporary file and flushes it to disk, then links it to its final name, which fails if the name exists. The folder is flushed before the command returns. If only that folder flush fails, the complete file stays published and the command exits 4. The file is readable by its owner only. On macOS the flush does not force the drive's own write cache.

**Tests**

```
python3.11 -m unittest discover -s ml/apps-audit/canaries -v
```

There are 59 tests on Python 3.11.15. They cover reproducibility from the seed, uniqueness, forced and cross-registry collisions, no overwrite, parallel saves, the folder lock, flushing to disk before returning, a folder flush that fails after publication, invalid and tampered files, negative controls never being plantable (also after swapped markers), and no real identifiers in the file. They use temporary folders only.

**Acceptance check**

- Reproduce the same IDs from the seed: done (`verify`).
- Reject collisions: done.
- Confirm there is a pre-deletion hit: not yet; this needs the Open WebUI pilot.
- Recreate the same baseline for each tool: the registry supports it. Not yet tried with any tool.
