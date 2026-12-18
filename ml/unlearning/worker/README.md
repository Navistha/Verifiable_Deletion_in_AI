# RabbitMQ worker

[ML 3 · Navistha](../../../docs/ml3/README.md) · [Interface or dependency](../../../docs/java1/unlearning.md)

**Planned work**

Consume a model task from Java 1 and route it through the agreed policy. Return the model, request, attempt and check evidence using the shared envelope and draft results.

**Acceptance check**

Exercise duplicate delivery, a failed check, a late attempt and recovery after interruption. Confirm the Java side refuses unproven results under STRICT.
