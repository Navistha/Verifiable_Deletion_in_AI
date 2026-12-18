# Unlearning methods

[ML 3 · Navistha](../../../docs/ml3/README.md) · [Interface or dependency](../../early-ml/HANDOVER.md)

**Planned work**

Expose retain-set fine-tuning, NegGrad+ or SCRUB, SISA shard retraining and full retraining through a common interface. Use the same forget set and ML 2 checks.

**Acceptance check**

Run each step on a small matched input. Record failures, quality and GPU time relative to full retraining. Hand the results to the ladder study.
