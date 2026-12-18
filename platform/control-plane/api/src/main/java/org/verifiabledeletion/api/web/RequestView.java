package org.verifiabledeletion.api.web;

import org.verifiabledeletion.api.request.DeletionRequestRecord;
import org.verifiabledeletion.api.request.RequestEventRecord;
import org.verifiabledeletion.api.request.RetainedPieceRecord;
import org.verifiabledeletion.api.request.StoreTaskRecord;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/**
 * What GET /api/v1/deletion-requests/{id} returns. A separate "view" type means we can
 * change the tables without changing what API callers see, and the other way round.
 */
public record RequestView(
        UUID id,
        String subjectId,
        String status,
        String modelBranch,
        Instant deadline,
        Instant createdAt,
        List<TaskView> stores,
        List<RetainedView> retained,
        List<EventView> history) {

    /** A piece this request did not delete because a retention rule keeps it (empty when retention is off). */
    public record RetainedView(String kind, String store, String locator, String dataType, String decision,
                               Instant eraseOn, String rule, UUID releasedBy) {
    }

    public record TaskView(String store, String state, int attempts, int maxAttempts, Instant nextAttemptAt,
                           String note, JsonNode lastResult) {
    }

    public record EventView(String from, String to, String reason, Instant at) {
    }

    static RequestView of(DeletionRequestRecord r, List<StoreTaskRecord> tasks, List<RetainedPieceRecord> retained,
                          List<RequestEventRecord> events, JsonMapper json) {
        return new RequestView(r.id(), r.subjectId(), r.status().name(), r.modelBranch().name(), r.deadline(), r.createdAt(),
                tasks.stream().map(t -> new TaskView(t.store(), t.state().name(), t.attempts(), t.maxAttempts(), t.nextAttemptAt(), t.note(),
                        t.lastResult() == null ? null : json.readTree(t.lastResult()))).toList(),
                retained.stream().map(p -> new RetainedView(p.kind(), p.store(), p.locator(), p.dataType(), p.decision(),
                        p.eraseOn(), p.rule(), p.supersededBy())).toList(),
                events.stream().map(e -> new EventView(
                        e.fromStatus() == null ? null : e.fromStatus().name(), e.toStatus().name(), e.reason(), e.at())).toList());
    }
}
