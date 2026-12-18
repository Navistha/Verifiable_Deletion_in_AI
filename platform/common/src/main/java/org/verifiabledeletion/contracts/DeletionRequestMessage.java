package org.verifiabledeletion.contracts;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.time.Instant;

/** Contract 1: the body a client POSTs to ask for a deletion. */
@JsonInclude(JsonInclude.Include.NON_NULL) // the schemas say: leave optional fields out, never send null
public record DeletionRequestMessage(
        String schemaVersion,
        String subjectId,
        String idempotencyKey,
        Reason reason,
        Instant deadline) {

    public enum Reason { USER_REQUEST, ACCOUNT_CLOSED, RETENTION_EXPIRED }

    /** The schema allows leaving reason out; this is the default it documents. */
    public Reason reasonOrDefault() {
        return reason == null ? Reason.USER_REQUEST : reason;
    }
}
