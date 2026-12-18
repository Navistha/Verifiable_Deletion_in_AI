# Independent scans

[ML 1 · Nehal](../../../docs/ml1/README.md) · [Interface or dependency](../canaries/README.md)

**Planned work**

Put the Chroma and Weaviate scanners, nearest-neighbour probes and compaction worker here. Use the canary registry and pinned deployments. Keep prediction and observation independent.

**Acceptance check**

Check a known hit, a known absence and an unavailable index. Save one row per store in [survival.csv](../audit-runs/survival.csv). Mark a failed scan inconclusive, leaving unknown counts blank.
