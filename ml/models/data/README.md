# Dataset and ownership

[ML 2 · Mridul](../../../docs/ml2/README.md) · [Interface or dependency](../../early-ml/HANDOVER.md)

**Planned work**

Record the dataset card, tagging rule and split generator. Accept the seeded split from ML 1. Keep only small manifests here and version large data in the [registry](../../../registry/ml2/).

**Acceptance check**

Rebuild the split. Compare checksums, verify expected owner membership and ensure forget and retain records are disjoint. Document intentional overlap between users.
