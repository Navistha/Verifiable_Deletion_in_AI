package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.time.Instant;
import java.util.UUID;

/**
 * Contract 3: the wrapper around every RabbitMQ message.
 *
 * @param <T> the payload type. This is generics in action: BusEnvelope&lt;StoreDeleteCommand&gt;
 *            and BusEnvelope&lt;StoreHandlerResult&gt; share one envelope class but the
 *            compiler still knows exactly what is inside each.
 */
@JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
public record BusEnvelope<T>(
        String schemaVersion,
        UUID messageId,
        String idempotencyKey,
        UUID requestId,
        Type type,
        int attempt,
        Instant createdAt,
        T payload) {

    public static final String VERSION = "0.1";

    public enum Type { STORE_DELETE_COMMAND, STORE_RESULT, UNLEARN_REQUEST, UNLEARN_RESULT, REQUEST_STATUS_EVENT }

    /** Convenience factory for a first attempt. */
    public static <T> BusEnvelope<T> first(String idempotencyKey, UUID requestId, Type type, T payload, Instant now) {
        return new BusEnvelope<>(VERSION, UUID.randomUUID(), idempotencyKey, requestId, type, 1, now, payload);
    }
}
