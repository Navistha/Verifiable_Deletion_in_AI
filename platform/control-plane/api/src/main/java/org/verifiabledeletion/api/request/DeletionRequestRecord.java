package org.verifiabledeletion.api.request;

import org.verifiabledeletion.completion.ModelBranch;
import org.verifiabledeletion.contracts.RequestStatus;

import java.time.Instant;
import java.util.UUID;

/** One row of the deletion_request table. */
public record DeletionRequestRecord(
        UUID id,
        String subjectId,
        String idempotencyKey,
        String reason,
        RequestStatus status,
        ModelBranch modelBranch,
        Instant deadline,
        Instant createdAt,
        Instant updatedAt) {
}
