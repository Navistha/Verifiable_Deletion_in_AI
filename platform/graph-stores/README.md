# Optional graph work

[Java 1 · Amaan](../../docs/java1/README.md) · [Related files](../../paper/sections/lineage-design.md)

**What belongs here**

Keep the existing deletion planner and lineage cleanup in the [lineage module](../control-plane/lineage/). Use this area only if the knowledge graph extension proceeds.

**How to check the work**

Create one fact with a single source and one with two sources. Deleting a source must preserve the fact still supported by another document.
