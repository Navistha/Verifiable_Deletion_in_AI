package org.verifiabledeletion.api.request;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;
import org.verifiabledeletion.completion.ModelBranch;
import org.verifiabledeletion.completion.StoreTask;
import org.verifiabledeletion.contracts.RequestStatus;

import java.sql.Timestamp;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

/**
 * All SQL for requests, events and store tasks. Nothing else in the app writes these tables.
 * Times are passed in from the caller's Clock (never SQL now()), so tests can control time.
 */
@Repository
public class DeletionRequestRepository {

    private final JdbcClient jdbc;

    public DeletionRequestRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    // ------------------------------------------------------------ requests

    /** Inserts a new request unless the idempotency key exists. Returns true if inserted. */
    public boolean insertIfNewKey(UUID id, String subjectId, String key, String reason, Instant deadline, Instant now) {
        return jdbc.sql("""
                        insert into deletion_request
                            (id, subject_id, idempotency_key, reason, status, deadline, created_at, updated_at)
                        values (:id, :subject, :key, :reason, 'RECEIVED', :deadline, :now, :now)
                        on conflict (idempotency_key) do nothing
                        """)
                .param("id", id).param("subject", subjectId).param("key", key).param("reason", reason)
                .param("deadline", ts(deadline)).param("now", ts(now))
                .update() == 1;
    }

    public Optional<DeletionRequestRecord> findById(UUID id) {
        return jdbc.sql("select * from deletion_request where id = :id")
                .param("id", id).query(DeletionRequestRecord.class).optional();
    }

    /** The request for this subject that is still in progress, if any (there can be at most one). */
    public Optional<DeletionRequestRecord> findOpenBySubject(String subjectId) {
        return jdbc.sql("""
                        select * from deletion_request
                        where subject_id = :subject and status in ('RECEIVED', 'FANNED_OUT', 'PARTIALLY_DONE')
                        """)
                .param("subject", subjectId).query(DeletionRequestRecord.class).optional();
    }

    public Optional<DeletionRequestRecord> findByIdempotencyKey(String key) {
        return jdbc.sql("select * from deletion_request where idempotency_key = :key")
                .param("key", key).query(DeletionRequestRecord.class).optional();
    }

    /**
     * Locks the request row until the current transaction ends. Two result messages for the
     * same request are then processed one after the other, so the second one always sees the
     * first one's update. Without this, both could decide "still waiting" and the request
     * would never complete.
     */
    public Optional<DeletionRequestRecord> lockById(UUID id) {
        return jdbc.sql("select * from deletion_request where id = :id for update")
                .param("id", id).query(DeletionRequestRecord.class).optional();
    }

    /** Compare-and-set: only changes the status if it is still {@code from}. Returns true on success. */
    public boolean updateStatus(UUID id, RequestStatus from, RequestStatus to, Instant now) {
        return jdbc.sql("update deletion_request set status = :to, updated_at = :now where id = :id and status = :from")
                .param("id", id).param("from", from.name()).param("to", to.name()).param("now", ts(now))
                .update() == 1;
    }

    public void updateModelBranch(UUID id, ModelBranch branch, Instant now) {
        jdbc.sql("update deletion_request set model_branch = :b, updated_at = :now where id = :id")
                .param("id", id).param("b", branch.name()).param("now", ts(now)).update();
    }

    public List<UUID> findOverdue(Instant now) {
        return jdbc.sql("""
                        select id from deletion_request
                        where status in ('RECEIVED', 'FANNED_OUT', 'PARTIALLY_DONE') and deadline <= :now
                        """)
                .param("now", ts(now)).query(UUID.class).list();
    }

    // ------------------------------------------------------------ events

    public void insertEvent(UUID requestId, RequestStatus from, RequestStatus to, String reason, Instant at) {
        jdbc.sql("""
                        insert into request_event (request_id, from_status, to_status, reason, at)
                        values (:rid, :from, :to, :reason, :at)
                        """)
                .param("rid", requestId).param("from", from == null ? null : from.name()).param("to", to.name())
                .param("reason", reason).param("at", ts(at))
                .update();
    }

    public List<RequestEventRecord> events(UUID requestId) {
        return jdbc.sql("select from_status, to_status, reason, at from request_event where request_id = :rid order by id")
                .param("rid", requestId).query(RequestEventRecord.class).list();
    }

    // ------------------------------------------------------------ store tasks

    /** A task whose first command is being sent now (attempts = 1). */
    public void insertPendingTask(UUID requestId, String store, String commandJson, int maxAttempts,
                                  Instant nextAttemptAt, Instant now) {
        jdbc.sql("""
                        insert into store_task (request_id, store, state, attempts, max_attempts, next_attempt_at, command, updated_at)
                        values (:rid, :store, 'PENDING', 1, :max, :next, :cmd, :now)
                        """)
                .param("rid", requestId).param("store", store).param("max", maxAttempts)
                .param("next", ts(nextAttemptAt)).param("cmd", commandJson).param("now", ts(now))
                .update();
    }

    /** A task we cannot even send (for example no queue exists for that store). */
    public void insertGivenUpTask(UUID requestId, String store, String commandJson, String note, Instant now) {
        jdbc.sql("""
                        insert into store_task (request_id, store, state, attempts, max_attempts, command, note, updated_at)
                        values (:rid, :store, 'GAVE_UP', 0, 0, :cmd, :note, :now)
                        """)
                .param("rid", requestId).param("store", store).param("cmd", commandJson)
                .param("note", note).param("now", ts(now))
                .update();
    }

    public List<StoreTaskRecord> tasks(UUID requestId) {
        return jdbc.sql("select * from store_task where request_id = :rid order by store")
                .param("rid", requestId).query(StoreTaskRecord.class).list();
    }

    public Optional<StoreTaskRecord> task(UUID requestId, String store) {
        return jdbc.sql("select * from store_task where request_id = :rid and store = :store")
                .param("rid", requestId).param("store", store).query(StoreTaskRecord.class).optional();
    }

    public void saveTaskResult(UUID requestId, String store, StoreTask.State state, Instant nextAttemptAt,
                               String resultJson, String note, Instant now) {
        jdbc.sql("""
                        update store_task
                        set state = :state, next_attempt_at = :next, last_result = :result, note = :note, updated_at = :now
                        where request_id = :rid and store = :store
                        """)
                .param("rid", requestId).param("store", store).param("state", state.name())
                .param("next", ts(nextAttemptAt)).param("result", resultJson).param("note", note).param("now", ts(now))
                .update();
    }

    /** Manual retry: back to PENDING, due now, with {@code extraAttempts} more attempts allowed. */
    public void reopenTask(UUID requestId, String store, int extraAttempts, String note, Instant now) {
        jdbc.sql("""
                        update store_task
                        set state = 'PENDING', max_attempts = attempts + :extra, next_attempt_at = :now,
                            note = :note, updated_at = :now
                        where request_id = :rid and store = :store
                        """)
                .param("rid", requestId).param("store", store).param("extra", extraAttempts)
                .param("note", note).param("now", ts(now))
                .update();
    }

    public void recordAttempt(UUID requestId, String store, int attempts, Instant nextAttemptAt, Instant now) {
        jdbc.sql("""
                        update store_task set attempts = :a, next_attempt_at = :next, last_result = null, updated_at = :now
                        where request_id = :rid and store = :store
                        """)
                .param("rid", requestId).param("store", store).param("a", attempts)
                .param("next", ts(nextAttemptAt)).param("now", ts(now))
                .update();
    }

    public void giveUp(UUID requestId, String store, String note, Instant now) {
        jdbc.sql("""
                        update store_task set state = 'GAVE_UP', next_attempt_at = null, note = :note, updated_at = :now
                        where request_id = :rid and store = :store
                        """)
                .param("rid", requestId).param("store", store).param("note", note).param("now", ts(now))
                .update();
    }

    /**
     * Pending tasks whose retry time has come. No lock here on purpose: the caller locks the
     * REQUEST row first and then re-reads the task. Always locking request-then-task, in that
     * order, everywhere, is what prevents two transactions from deadlocking each other.
     */
    public List<StoreTaskRecord> findDueTasks(Instant now, int limit) {
        return jdbc.sql("""
                        select t.* from store_task t
                        join deletion_request r on r.id = t.request_id
                        where t.state = 'PENDING' and t.next_attempt_at <= :now
                          and r.status in ('FANNED_OUT', 'PARTIALLY_DONE')
                        order by t.next_attempt_at
                        limit :n
                        """)
                .param("now", ts(now)).param("n", limit).query(StoreTaskRecord.class).list();
    }

    // ------------------------------------------------------------ idempotent consumer

    /** Returns true the first time a message id is seen, false for every repeat. */
    public boolean markProcessed(UUID messageId, Instant now) {
        return jdbc.sql("insert into processed_message (message_id, processed_at) values (:id, :now) on conflict do nothing")
                .param("id", messageId).param("now", ts(now)).update() == 1;
    }

    /** Forgets handled message ids older than the cutoff. Returns rows deleted. */
    public int purgeProcessed(Instant cutoff) {
        return jdbc.sql("delete from processed_message where processed_at < :cutoff")
                .param("cutoff", ts(cutoff)).update();
    }

    /**
     * Java's Instant can hold nanoseconds; PostgreSQL keeps microseconds and ROUNDS the rest.
     * Rounding up would store a time slightly in the future ("retry at 10:00:00.0000006" saved as
     * ".000001"), and a "next_attempt_at <= now" check made at that same instant would miss it.
     * Truncating here means what we store is never later than what we meant.
     */
    // ------------------------------------------------------------------ retention

    public void setRetentionBasis(UUID id, Instant basis) {
        jdbc.sql("update deletion_request set retention_basis_at = :b where id = :id")
                .param("id", id).param("b", ts(basis)).update();
    }

    /** When this request's retention periods started counting (its own creation, unless inherited). */
    public Instant retentionBasis(UUID id) {
        return jdbc.sql("select coalesce(retention_basis_at, created_at) from deletion_request where id = :id")
                .param("id", id).query(Timestamp.class).single().toInstant();
    }

    public void insertRetained(UUID requestId, String kind, String store, String locator, String dataType,
                               String decision, Instant eraseOn, String rule) {
        jdbc.sql("""
                        insert into retained_piece (request_id, kind, store, locator, data_type, decision, erase_on, rule)
                        values (:rid, :kind, :store, :locator, :type, :decision, :eraseOn, :rule)
                        """)
                .param("rid", requestId).param("kind", kind).param("store", store).param("locator", locator)
                .param("type", dataType).param("decision", decision).param("eraseOn", ts(eraseOn)).param("rule", rule)
                .update();
    }

    public List<RetainedPieceRecord> retained(UUID requestId) {
        return jdbc.sql("select * from retained_piece where request_id = :rid order by store, kind, locator")
                .param("rid", requestId).query(RetainedPieceRecord.class).list();
    }

    /** The pieces a follow-up request took over from earlier requests (its whole scope). */
    public List<RetainedPieceRecord> carriedInto(UUID followUpId) {
        return jdbc.sql("select * from retained_piece where superseded_by = :f")
                .param("f", followUpId).query(RetainedPieceRecord.class).list();
    }

    /** Hands every not-yet-taken row of {@code heldBy} to the follow-up request. */
    public int supersede(UUID heldBy, UUID followUpId) {
        return jdbc.sql("update retained_piece set superseded_by = :f where request_id = :rid and superseded_by is null")
                .param("f", followUpId).param("rid", heldBy).update();
    }

    /** Finished requests holding at least one piece whose retention date has come. */
    public List<UUID> findDueReleases(Instant now, int limit) {
        return jdbc.sql("""
                        select distinct r.request_id
                        from retained_piece r
                        join deletion_request d on d.id = r.request_id
                        where r.decision = 'ERASE_ON' and r.superseded_by is null and r.erase_on <= :now
                          and d.status in ('VERIFIED', 'FAILED', 'EXPIRED')
                        limit :n
                        """)
                .param("now", ts(now)).param("n", limit).query(UUID.class).list();
    }

    private static Timestamp ts(Instant instant) {
        return instant == null ? null : Timestamp.from(instant.truncatedTo(ChronoUnit.MICROS));
    }
}
