package org.verifiabledeletion.api.request;

/** What submit() did: created a new request, or returned the one with the same idempotency key. */
public record SubmitResult(DeletionRequestRecord request, boolean created) {
}
