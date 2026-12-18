package org.verifiabledeletion.api.request;

import org.verifiabledeletion.completion.StoreTask;

import java.time.Instant;
import java.util.UUID;

/** One row of the store_task table. command and lastResult are JSON text. */
public record StoreTaskRecord(
        UUID requestId,
        String store,
        StoreTask.State state,
        int attempts,
        int maxAttempts,
        Instant nextAttemptAt,
        String note,
        String command,
        String lastResult,
        Instant updatedAt) {
}
