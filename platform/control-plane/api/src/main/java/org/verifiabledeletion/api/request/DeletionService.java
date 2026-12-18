package org.verifiabledeletion.api.request;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.verifiabledeletion.api.config.DeletionProperties;
import org.verifiabledeletion.api.retention.RetentionPolicy;
import org.verifiabledeletion.bus.BusProperties;
import org.verifiabledeletion.bus.OutboxWriter;
import org.verifiabledeletion.completion.CompletionDecision;
import org.verifiabledeletion.completion.CompletionRule;
import org.verifiabledeletion.completion.ModelBranch;
import org.verifiabledeletion.completion.ModelTask;
import org.verifiabledeletion.completion.StoreTask;
import org.verifiabledeletion.contracts.BusEnvelope;
import org.verifiabledeletion.contracts.Contract;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.contracts.ContractViolationException;
import org.verifiabledeletion.contracts.DeletionRequestMessage;
import org.verifiabledeletion.contracts.RequestStatus;
import org.verifiabledeletion.contracts.RequestStatusEvent;
import org.verifiabledeletion.contracts.StoreDeleteCommand;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.contracts.UnlearnRequest;
import org.verifiabledeletion.contracts.UnlearnResult;
import org.verifiabledeletion.lineage.DeletionPlan;
import org.verifiabledeletion.lineage.LineageEntry;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.retention.RetentionDecision;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;

/**
 * The heart of the control plane: steps 4, 6, 7, 11 and 13 of the 13-step workflow.
 *
 *   submit()         4 + 6 + 7   accept a request, freeze the subject, plan from lineage, queue one command per store
 *   onResult()       11          record a handler's (or the ML worker's) report and re-check verified completion
 *   retryDue()       7           resend commands to stores that failed or never answered (exponential backoff)
 *   expireOverdue()              mark requests EXPIRED when their deadline passes
 *   retry() / close()            admin actions for a request stuck in PARTIALLY_DONE
 *   (on VERIFIED)    13          clean the lineage graph and leave a tombstone
 *
 * Every public method is one database transaction. Outgoing messages go through the
 * outbox in that same transaction, so a crash can delay a message but never lose it.
 *
 * Locking rule (prevents deadlocks): lock the request row first, then touch its tasks.
 */
@Service
public class DeletionService {

    private static final Logger log = LoggerFactory.getLogger(DeletionService.class);
    private static final TypeReference<BusEnvelope<StoreHandlerResult>> RESULT_ENVELOPE = new TypeReference<>() {
    };
    private static final TypeReference<BusEnvelope<UnlearnResult>> UNLEARN_ENVELOPE = new TypeReference<>() {
    };
    /** Model tasks share the store_task table; their "store" is this prefix + the model name. */
    public static final String MODEL_PREFIX = "model:";
    /** Idempotency keys of follow-up requests filed by the retention release job. */
    public static final String RELEASE_KEY_PREFIX = "retention-release:";

    private final DeletionRequestRepository repo;
    private final LineageService lineage;
    private final OutboxWriter outbox;
    private final CompletionRule completionRule;
    private final ContractValidator validator;
    private final JsonMapper json;
    private final BusProperties busProps;
    private final DeletionProperties deletionProps;
    private final RetentionPolicy retention;
    private final Clock clock;

    public DeletionService(DeletionRequestRepository repo, LineageService lineage, OutboxWriter outbox,
                           CompletionRule completionRule, ContractValidator validator, JsonMapper json,
                           BusProperties busProps, DeletionProperties deletionProps, RetentionPolicy retention,
                           Clock clock) {
        this.repo = repo;
        this.lineage = lineage;
        this.outbox = outbox;
        this.completionRule = completionRule;
        this.validator = validator;
        this.json = json;
        this.busProps = busProps;
        this.deletionProps = deletionProps;
        this.retention = retention;
        this.clock = clock;
    }

    // ------------------------------------------------------------------ submit

    @Transactional
    public SubmitResult submit(String requestJson) {
        return submit(requestJson, null);
    }

    /**
     * @param followUpOf null for a normal request. Otherwise the earlier request whose retained
     *                   pieces this one deletes: it inherits that request's retention basis, and
     *                   its scope is ONLY those pieces (not data the subject uploaded since).
     */
    private SubmitResult submit(String requestJson, UUID followUpOf) {
        validator.requireValid(Contract.DELETION_REQUEST, requestJson);
        DeletionRequestMessage message = json.readValue(requestJson, DeletionRequestMessage.class);
        Instant now = clock.instant();

        // 0. Keys starting with the release prefix belong to the retention job. A client using one
        //    could pre-empt (and so block) a real release.
        if (followUpOf == null && message.idempotencyKey().startsWith(RELEASE_KEY_PREFIX)) {
            throw new InvalidRequestException("idempotency keys starting with '" + RELEASE_KEY_PREFIX + "' are reserved");
        }
        // 1. Same idempotency key as before: return that request and do nothing else. The key must
        //    belong to the same subject: otherwise a caller who guessed or reused a key would be
        //    handed someone else's request.
        var sameKey = repo.findByIdempotencyKey(message.idempotencyKey());
        if (sameKey.isPresent()) {
            return existing(sameKey.get(), message);
        }
        // 2. Sanity checks the JSON Schema cannot express.
        Instant deadline = message.deadline() != null ? message.deadline() : now.plus(deletionProps.defaultDeadline());
        if (!deadline.isAfter(now)) {
            throw new InvalidRequestException("deadline " + deadline + " is not in the future");
        }
        // 3. One open request per subject (a unique index backs this up against races).
        repo.findOpenBySubject(message.subjectId()).ifPresent(open -> {
            throw new OpenRequestExistsException(message.subjectId(), open.id());
        });

        UUID id = UUID.randomUUID();
        if (!repo.insertIfNewKey(id, message.subjectId(), message.idempotencyKey(),
                message.reasonOrDefault().name(), deadline, now)) {
            // Another call with the same key won the race between step 1 and here.
            return existing(repo.findByIdempotencyKey(message.idempotencyKey()).orElseThrow(), message);
        }
        recordMove(id, null, RequestStatus.RECEIVED, "request accepted", now);

        Instant basis = followUpOf == null ? now : repo.retentionBasis(followUpOf);
        repo.setRetentionBasis(id, basis);
        Set<String> scope = null;
        if (followUpOf != null) {
            repo.supersede(followUpOf, id);
            scope = repo.carriedInto(id).stream().map(RetainedPieceRecord::pieceKey).collect(Collectors.toSet());
        }

        // Step 6: stop new uploads for this subject, then read the lineage graph BEFORE deleting anything.
        lineage.freeze(message.subjectId());
        DeletionPlan plan = lineage.plan(message.subjectId());

        // Retention (off by default): pieces a rule still keeps are recorded, not commanded.
        Map<String, List<LineageEntry>> toDelete = new LinkedHashMap<>();
        int retained = 0;
        for (LineageEntry entry : plan.toDelete().values().stream().flatMap(List::stream).toList()) {
            if (scope != null && !scope.contains(pieceKey(entry))) {
                continue; // a follow-up touches only the pieces it took over
            }
            switch (retention.decide(entry, basis)) {
                case RetentionDecision.EraseNow _ -> toDelete.computeIfAbsent(entry.store(), k -> new ArrayList<>()).add(entry);
                case RetentionDecision.EraseOn e -> {
                    repo.insertRetained(id, entry.kind().name(), entry.store(), entry.locator(), retention.dataType(entry),
                            RetainedPieceRecord.ERASE_ON, e.when(), e.rule());
                    retained++;
                }
                case RetentionDecision.Hold h -> {
                    repo.insertRetained(id, entry.kind().name(), entry.store(), entry.locator(), retention.dataType(entry),
                            RetainedPieceRecord.HOLD, null, h.reason());
                    retained++;
                }
            }
        }
        String retainedNote = retained == 0 ? "" : "; " + retained + " piece(s) retained by retention rules (see 'retained')";

        if (toDelete.isEmpty()) {
            String why = retained > 0 ? "nothing may be deleted yet" + retainedNote
                    : followUpOf != null ? "the retained pieces are no longer in the lineage graph"
                    : plan.keptShared().isEmpty() ? "lineage graph holds no data for this subject"
                    : "every piece is shared with other subjects and was kept";
            finish(repo.findById(id).orElseThrow(), why, now);
            return new SubmitResult(repo.findById(id).orElseThrow(), true);
        }

        // Step 7: one command per store (and one unlearn request per model), saved in the outbox
        // in this same transaction.
        Instant firstRetry = now.plus(busProps.backoffBefore(2));
        int unroutable = 0;
        int models = 0;
        for (Map.Entry<String, List<LineageEntry>> perStore : toDelete.entrySet()) {
            String store = perStore.getKey();
            List<LineageEntry> data = perStore.getValue().stream().filter(e -> e.kind() != PieceKind.MODEL_SHARD).toList();
            List<LineageEntry> shards = perStore.getValue().stream().filter(e -> e.kind() == PieceKind.MODEL_SHARD).toList();
            if (!shards.isEmpty()) {
                // Training data inside a model: deleting rows cannot remove it, the model must unlearn it.
                UnlearnRequest unlearn = new UnlearnRequest(id, store,
                        shards.stream().map(LineageEntry::locator).toList(), deadline);
                repo.insertPendingTask(id, MODEL_PREFIX + store, json.writeValueAsString(unlearn),
                        busProps.maxAttempts(), now.plus(deletionProps.unlearningSilence()), now);
                outbox.append(BusProperties.ML_EXCHANGE, BusProperties.ML_ROUTING_KEY, unlearnEnvelope(unlearn, 1, now));
                models++;
            }
            if (data.isEmpty()) {
                continue;
            }
            List<StoreDeleteCommand.Target> targets = data.stream()
                    .map(e -> new StoreDeleteCommand.Target(e.kind().name(), e.locator(), e.contentHash()))
                    .toList();
            StoreDeleteCommand command = new StoreDeleteCommand(id, store, targets, true);
            String commandJson = json.writeValueAsString(command);
            if (!busProps.hasStore(store)) {
                // No queue exists for this store, so no handler can ever answer. Say so now
                // instead of burning retries; the request will end PARTIALLY_DONE with this note.
                repo.insertGivenUpTask(id, store, commandJson,
                        "no queue configured for store '" + store + "' (add it to vd.bus.stores)", now);
                unroutable++;
                continue;
            }
            repo.insertPendingTask(id, store, commandJson, busProps.maxAttempts(), firstRetry, now);
            outbox.append(BusProperties.COMMANDS_EXCHANGE, BusProperties.storeRoutingKey(store),
                    commandEnvelope(command, 1, now));
        }
        if (models > 0) {
            repo.updateModelBranch(id, ModelBranch.PENDING, now);
        }
        int tasks = repo.tasks(id).size();
        move(id, RequestStatus.RECEIVED, RequestStatus.FANNED_OUT,
                (tasks - unroutable - models) + " store(s) told; " + models + " model(s) asked to unlearn; "
                        + unroutable + " store(s) without a queue; " + plan.keptShared().size() + " shared piece(s) kept"
                        + retainedNote, now);
        if (unroutable == tasks) {
            evaluate(repo.lockById(id).orElseThrow(), now);
        }
        return new SubmitResult(repo.findById(id).orElseThrow(), true);
    }

    private static SubmitResult existing(DeletionRequestRecord request, DeletionRequestMessage message) {
        if (!request.subjectId().equals(message.subjectId())
                || !request.reason().equals(message.reasonOrDefault().name())) {
            throw new InvalidRequestException("this idempotency key was already used for a different request");
        }
        return new SubmitResult(request, false);
    }

    // ------------------------------------------------------------------ results

    /**
     * Handles one STORE_RESULT message (contract 3 envelope around contract 4).
     *
     * Throws {@link RejectedMessageException} for a message that can never succeed; the listener
     * sends that straight to the dead-letter queue. Any other exception (database down, ...) is
     * retried by the listener first.
     */
    @Transactional
    public void onResult(String envelopeJson) {
        BusEnvelope.Type type = envelopeType(envelopeJson);
        switch (type) {
            case STORE_RESULT -> onStoreResult(envelopeJson);
            case UNLEARN_RESULT -> onUnlearnResult(envelopeJson);
            default -> throw new RejectedMessageException("expected STORE_RESULT or UNLEARN_RESULT but got " + type);
        }
    }

    private BusEnvelope.Type envelopeType(String envelopeJson) {
        try {
            validator.requireValid(Contract.BUS_ENVELOPE, envelopeJson);
        } catch (ContractViolationException e) {
            throw new RejectedMessageException(e.getMessage());
        }
        return BusEnvelope.Type.valueOf(json.readTree(envelopeJson).get("type").asString());
    }

    /** Kept public for tests and for callers that know the type. */
    @Transactional
    public void onStoreResult(String envelopeJson) {
        BusEnvelope<StoreHandlerResult> envelope = parseResult(envelopeJson);
        Instant now = clock.instant();
        if (!repo.markProcessed(envelope.messageId(), now)) {
            log.info("Ignoring duplicate message {}", envelope.messageId());
            return;
        }
        StoreHandlerResult result = envelope.payload();

        DeletionRequestRecord request = repo.lockById(result.requestId())
                .orElseThrow(() -> new RejectedMessageException("result for unknown request " + result.requestId()));
        StoreTaskRecord task = repo.task(request.id(), result.store())
                .orElseThrow(() -> new RejectedMessageException(
                        "request " + request.id() + " never asked store '" + result.store() + "'"));

        if (RequestStateMachine.isTerminal(request.status())) {
            log.info("Request {} already {}; late result from {} ignored", request.id(), request.status(), result.store());
            return;
        }
        if (task.state() != StoreTask.State.PENDING) {
            log.info("{} on {} is already {}; result ignored", result.store(), request.id(), task.state());
            return;
        }
        now = clock.instant(); // refresh after waiting for the request lock
        if (expireIfDue(request, now)) {
            return;
        }
        if (envelope.attempt() > task.attempts()) {
            throw new RejectedMessageException("result for an attempt that has not been sent");
        }
        boolean failed = result.outcome() == StoreHandlerResult.Outcome.FAILED;
        // Only the current attempt can supply evidence. A manual retry leaves the previous
        // result in place until recordAttempt queues the next command in the same transaction.
        if (envelope.attempt() < task.attempts() || task.lastResult() != null) {
            return;
        }

        String resultJson = json.writeValueAsString(result);
        if (failed) {
            if (task.attempts() >= task.maxAttempts()) {
                repo.saveTaskResult(request.id(), result.store(), StoreTask.State.GAVE_UP, null, resultJson,
                        "failed on attempt " + task.attempts() + " of " + task.maxAttempts(), now);
            } else {
                // Keep it PENDING and let retryDue() resend after the backoff.
                Instant next = now.plus(busProps.backoffBefore(task.attempts() + 1));
                repo.saveTaskResult(request.id(), result.store(), StoreTask.State.PENDING, next, resultJson,
                        "failed on attempt " + task.attempts() + "; retry at " + next, now);
            }
        } else {
            String problem = CompletionRule.problemWith(result);
            repo.saveTaskResult(request.id(), result.store(), StoreTask.State.REPORTED, null, resultJson,
                    problem == null ? "proven" : "not proof: " + problem, now);
        }
        evaluate(repo.lockById(request.id()).orElseThrow(), now);
    }

    /** Same rules as a store result (dedupe, unknown request, stale results, attempts), for a model. */
    @Transactional
    public void onUnlearnResult(String envelopeJson) {
        BusEnvelope<UnlearnResult> envelope = parseUnlearn(envelopeJson);
        Instant now = clock.instant();
        if (!repo.markProcessed(envelope.messageId(), now)) {
            log.info("Ignoring duplicate message {}", envelope.messageId());
            return;
        }
        UnlearnResult result = envelope.payload();
        String taskName = MODEL_PREFIX + result.model();
        DeletionRequestRecord request = repo.lockById(result.requestId())
                .orElseThrow(() -> new RejectedMessageException("unlearn result for unknown request " + result.requestId()));
        StoreTaskRecord task = repo.task(request.id(), taskName)
                .orElseThrow(() -> new RejectedMessageException(
                        "request " + request.id() + " never asked model '" + result.model() + "' to unlearn"));
        if (RequestStateMachine.isTerminal(request.status()) || task.state() != StoreTask.State.PENDING) {
            log.info("Unlearn result for {} on {} ignored (request {}, task {})", result.model(), request.id(),
                    request.status(), task.state());
            return;
        }
        now = clock.instant(); // refresh after waiting for the request lock
        if (expireIfDue(request, now)) {
            return;
        }
        if (envelope.attempt() > task.attempts()) {
            throw new RejectedMessageException("result for an attempt that has not been sent");
        }
        boolean failed = result.outcome() == UnlearnResult.Outcome.FAILED;
        // Only the current attempt can supply evidence. A manual retry leaves the previous
        // result in place until recordAttempt queues the next command in the same transaction.
        if (envelope.attempt() < task.attempts() || task.lastResult() != null) {
            return;
        }
        String resultJson = json.writeValueAsString(result);
        if (failed && task.attempts() < task.maxAttempts()) {
            Instant next = now.plus(busProps.backoffBefore(task.attempts() + 1));
            repo.saveTaskResult(request.id(), taskName, StoreTask.State.PENDING, next, resultJson,
                    "unlearning failed on attempt " + task.attempts() + "; retry at " + next, now);
        } else if (failed) {
            repo.saveTaskResult(request.id(), taskName, StoreTask.State.GAVE_UP, null, resultJson,
                    "unlearning failed on attempt " + task.attempts() + " of " + task.maxAttempts(), now);
        } else {
            String problem = CompletionRule.problemWithUnlearning(result);
            repo.saveTaskResult(request.id(), taskName, StoreTask.State.REPORTED, null, resultJson,
                    problem == null ? "proven" : "not proof: " + problem, now);
        }
        evaluate(repo.lockById(request.id()).orElseThrow(), now);
    }

    private BusEnvelope<UnlearnResult> parseUnlearn(String envelopeJson) {
        try {
            validator.requireValid(Contract.BUS_ENVELOPE, envelopeJson);
            validator.requireValid(Contract.UNLEARN_RESULT, json.readTree(envelopeJson).get("payload").toString());
        } catch (ContractViolationException e) {
            throw new RejectedMessageException(e.getMessage());
        }
        BusEnvelope<UnlearnResult> envelope = json.readValue(envelopeJson, UNLEARN_ENVELOPE);
        if (envelope.type() != BusEnvelope.Type.UNLEARN_RESULT) {
            throw new RejectedMessageException("expected UNLEARN_RESULT but got " + envelope.type());
        }
        if (!envelope.requestId().equals(envelope.payload().requestId())) {
            throw new RejectedMessageException("envelope requestId " + envelope.requestId()
                    + " differs from payload requestId " + envelope.payload().requestId());
        }
        return envelope;
    }

    private BusEnvelope<StoreHandlerResult> parseResult(String envelopeJson) {
        try {
            validator.requireValid(Contract.BUS_ENVELOPE, envelopeJson);
            JsonNode tree = json.readTree(envelopeJson);
            validator.requireValid(Contract.STORE_HANDLER_RESULT, tree.get("payload").toString());
        } catch (ContractViolationException e) {
            throw new RejectedMessageException(e.getMessage());
        }
        BusEnvelope<StoreHandlerResult> envelope = json.readValue(envelopeJson, RESULT_ENVELOPE);
        if (envelope.type() != BusEnvelope.Type.STORE_RESULT) {
            throw new RejectedMessageException("expected STORE_RESULT but got " + envelope.type());
        }
        if (!envelope.requestId().equals(envelope.payload().requestId())) {
            throw new RejectedMessageException("envelope requestId " + envelope.requestId()
                    + " differs from payload requestId " + envelope.payload().requestId());
        }
        return envelope;
    }

    // ------------------------------------------------------------------ retries and expiry

    /** Resends commands whose retry time has come; gives up after maxAttempts. Returns tasks touched. */
    @Transactional
    public int retryDue() {
        Instant now = clock.instant();
        List<StoreTaskRecord> due = repo.findDueTasks(now, 100);
        int touched = 0;
        for (StoreTaskRecord candidate : due) {
            DeletionRequestRecord request = repo.lockById(candidate.requestId()).orElseThrow();
            // Re-read under the lock: a result may have arrived, or another app instance may have resent it.
            StoreTaskRecord task = repo.task(candidate.requestId(), candidate.store()).orElseThrow();
            if (task.state() != StoreTask.State.PENDING || task.nextAttemptAt() == null
                    || task.nextAttemptAt().isAfter(now) || RequestStateMachine.isTerminal(request.status())) {
                continue;
            }
            now = clock.instant();
            if (expireIfDue(request, now)) {
                continue;
            }
            touched++;
            if (task.attempts() >= task.maxAttempts()) {
                repo.giveUp(task.requestId(), task.store(),
                        "no acceptable answer after " + task.attempts() + " attempt(s)", now);
                evaluate(repo.lockById(request.id()).orElseThrow(), now);
                continue;
            }
            int attempt = task.attempts() + 1;
            boolean model = task.store().startsWith(MODEL_PREFIX);
            Instant next = now.plus(model ? deletionProps.unlearningSilence() : busProps.backoffBefore(attempt + 1));
            repo.recordAttempt(task.requestId(), task.store(), attempt, next, now);
            if (model) {
                UnlearnRequest unlearn = json.readValue(task.command(), UnlearnRequest.class);
                outbox.append(BusProperties.ML_EXCHANGE, BusProperties.ML_ROUTING_KEY, unlearnEnvelope(unlearn, attempt, now));
            } else {
                StoreDeleteCommand command = json.readValue(task.command(), StoreDeleteCommand.class);
                outbox.append(BusProperties.COMMANDS_EXCHANGE, BusProperties.storeRoutingKey(task.store()),
                        commandEnvelope(command, attempt, now));
            }
            log.info("Retrying {} for request {} (attempt {} of {})", task.store(), task.requestId(), attempt, task.maxAttempts());
        }
        return touched;
    }

    @Transactional
    public int expireOverdue() {
        Instant now = clock.instant();
        List<UUID> overdue = repo.findOverdue(now);
        for (UUID id : overdue) {
            DeletionRequestRecord request = repo.lockById(id).orElseThrow();
            expireIfDue(request, now);
        }
        return overdue.size();
    }

    // ------------------------------------------------------------------ retention release

    /** Finished requests holding pieces whose retention date has come (for the release job). */
    @Transactional(readOnly = true)
    public List<UUID> dueRetentionReleases() {
        return retention.enabled() ? repo.findDueReleases(clock.instant(), 50) : List.of();
    }

    /**
     * Files a follow-up request (reason RETENTION_EXPIRED) that deletes the pieces {@code heldBy}
     * had to keep. Pieces whose date has not come yet are simply retained again by the follow-up,
     * which then gets its own release later. Does nothing while the subject has an open request:
     * the next tick tries again. Returns the follow-up, if one was filed.
     */
    @Transactional
    public java.util.Optional<UUID> releaseRetention(UUID heldBy) {
        DeletionRequestRecord held = repo.lockById(heldBy).orElseThrow(() -> new RequestNotFoundException(heldBy));
        var existingRelease = repo.findByIdempotencyKey(RELEASE_KEY_PREFIX + heldBy);
        if (existingRelease.isPresent()) {
            return existingRelease.map(DeletionRequestRecord::id);
        }
        Instant now = clock.instant();
        boolean due = retention.enabled() && RequestStateMachine.isTerminal(held.status())
                && repo.retained(heldBy).stream().anyMatch(p -> p.supersededBy() == null
                        && RetainedPieceRecord.ERASE_ON.equals(p.decision())
                        && p.eraseOn() != null && !p.eraseOn().isAfter(now));
        if (!due || repo.findOpenBySubject(held.subjectId()).isPresent()) {
            return java.util.Optional.empty();
        }
        String body = json.writeValueAsString(Map.of(
                "schemaVersion", "0.1",
                "subjectId", held.subjectId(),
                "idempotencyKey", RELEASE_KEY_PREFIX + heldBy,
                "reason", "RETENTION_EXPIRED"));
        SubmitResult result = submit(body, heldBy);
        log.info("Retention ended for pieces of request {}: follow-up request {}", heldBy, result.request().id());
        return java.util.Optional.of(result.request().id());
    }

    // ------------------------------------------------------------------ admin actions

    /**
     * For a PARTIALLY_DONE request: send the command again to every store that gave up or whose
     * report was not proof, with a fresh budget of attempts. Use after fixing the store.
     */
    @Transactional
    public List<String> retry(UUID id) {
        DeletionRequestRecord request = repo.lockById(id).orElseThrow(() -> new RequestNotFoundException(id));
        if (request.status() != RequestStatus.PARTIALLY_DONE) {
            throw new IllegalActionException("only a PARTIALLY_DONE request can be retried; this one is " + request.status());
        }
        Instant now = clock.instant();
        if (!request.deadline().isAfter(now)) {
            throw new IllegalActionException("request deadline has passed");
        }
        List<String> retried = repo.tasks(id).stream()
                .filter(t -> t.state() == StoreTask.State.GAVE_UP
                        || (t.state() == StoreTask.State.REPORTED && t.lastResult() != null && !isProof(t)))
                .filter(t -> t.store().startsWith(MODEL_PREFIX) || busProps.hasStore(t.store()))
                .map(StoreTaskRecord::store)
                .toList();
        if (retried.isEmpty()) {
            throw new IllegalActionException("no store can be retried (stores without a queue need configuration first)");
        }
        for (String store : retried) {
            repo.reopenTask(id, store, busProps.maxAttempts(), "manual retry at " + now, now);
        }
        repo.insertEvent(id, request.status(), request.status(), "manual retry of " + retried, now);
        log.info("Manual retry of {} for request {}", retried, id);
        return retried;
    }

    /** For a PARTIALLY_DONE request that cannot be finished: close it as FAILED, with a reason. */
    @Transactional
    public void close(UUID id, String reason) {
        Instant now = clock.instant();
        DeletionRequestRecord request = repo.lockById(id).orElseThrow(() -> new RequestNotFoundException(id));
        if (request.status() != RequestStatus.PARTIALLY_DONE) {
            throw new IllegalActionException("only a PARTIALLY_DONE request can be closed; this one is " + request.status());
        }
        if (reason == null || reason.isBlank()) {
            throw new InvalidRequestException("a reason is required to close a request");
        }
        move(id, RequestStatus.PARTIALLY_DONE, RequestStatus.FAILED, "closed by admin: " + reason, now);
    }

    // ------------------------------------------------------------------ helpers

    /** Step 11: apply the verified-completion rule; step 13 on success. */
    private void evaluate(DeletionRequestRecord request, Instant now) {
        List<StoreTask> stores = new ArrayList<>();
        List<ModelTask> models = new ArrayList<>();
        for (StoreTaskRecord t : repo.tasks(request.id())) {
            if (t.store().startsWith(MODEL_PREFIX)) {
                models.add(new ModelTask(t.store().substring(MODEL_PREFIX.length()), t.state(),
                        t.lastResult() == null ? null : json.readValue(t.lastResult(), UnlearnResult.class)));
            } else {
                stores.add(new StoreTask(t.store(), t.state(),
                        t.lastResult() == null ? null : json.readValue(t.lastResult(), StoreHandlerResult.class)));
            }
        }
        ModelBranch branch = modelBranch(models);
        if (branch != request.modelBranch()) {
            repo.updateModelBranch(request.id(), branch, now);
        }
        CompletionDecision decision = completionRule.evaluate(stores, models, deletionProps.unlearningPolicy());
        String reasons = String.join("; ", decision.reasons());
        switch (decision.verdict()) {
            case WAITING -> { }
            case VERIFIED -> {
                int retained = repo.retained(request.id()).size();
                finish(request,
                        retained == 0 ? reasons : reasons + "; " + retained + " piece(s) retained by retention rules", now);
            }
            case PARTIALLY_DONE -> {
                if (request.status() != RequestStatus.PARTIALLY_DONE) {
                    move(request.id(), request.status(), RequestStatus.PARTIALLY_DONE, reasons, now);
                }
            }
        }
    }

    /**
     * Step 13. Removes from the lineage graph exactly what this request deleted: everything the
     * subject owns alone, minus what retention kept, and for a follow-up only the pieces it took over.
     */
    private void finish(DeletionRequestRecord request, String reason, Instant now) {
        List<RetainedPieceRecord> carried = repo.carriedInto(request.id());
        Set<String> scope = carried.isEmpty() ? null
                : carried.stream().map(RetainedPieceRecord::pieceKey).collect(Collectors.toSet());
        Set<String> kept = repo.retained(request.id()).stream().map(RetainedPieceRecord::pieceKey).collect(Collectors.toSet());
        // Owners may have changed since fan-out. A receipt for one store is evidence only
        // for the exact targets sent, even if a new target lives in that same store.
        List<LineageEntry> eligible = lineage.lockForCompletion(request.subjectId()).stream()
                .filter(LineageEntry::exclusive)
                .filter(e -> scope == null || scope.contains(pieceKey(e)))
                .filter(e -> !kept.contains(pieceKey(e)))
                .toList();
        Set<String> current = eligible.stream().map(DeletionService::pieceKey).collect(Collectors.toSet());
        if (!current.equals(dispatchedPieces(request.id()))) {
            String why = "Lineage ownership changed. Close any partial request and submit again with a new key.";
            if (request.status() == RequestStatus.PARTIALLY_DONE) {
                repo.insertEvent(request.id(), request.status(), request.status(), why, now);
            } else {
                RequestStatus next = request.status() == RequestStatus.RECEIVED
                        ? RequestStatus.FAILED : RequestStatus.PARTIALLY_DONE;
                move(request.id(), request.status(), next, why, now);
            }
            return;
        }
        move(request.id(), request.status(), RequestStatus.VERIFIED, reason, now);
        Set<Long> remove = eligible.stream().map(LineageEntry::nodeId).collect(Collectors.toSet());
        lineage.cleanup(request.subjectId(), request.id(), remove, scope == null);
    }

    private Set<String> dispatchedPieces(UUID requestId) {
        Set<String> sent = new java.util.HashSet<>();
        for (StoreTaskRecord task : repo.tasks(requestId)) {
            if (task.store().startsWith(MODEL_PREFIX)) {
                UnlearnRequest command = json.readValue(task.command(), UnlearnRequest.class);
                for (String locator : command.targets()) {
                    sent.add(PieceKind.MODEL_SHARD.name() + "|" + command.model() + "|" + locator);
                }
            } else {
                StoreDeleteCommand command = json.readValue(task.command(), StoreDeleteCommand.class);
                for (StoreDeleteCommand.Target target : command.targets()) {
                    sent.add(target.kind() + "|" + command.store() + "|" + target.locator());
                }
            }
        }
        return sent;
    }

    private static String pieceKey(LineageEntry e) {
        return e.kind().name() + "|" + e.store() + "|" + e.locator();
    }

    private ModelBranch modelBranch(List<ModelTask> models) {
        if (models.isEmpty()) {
            return ModelBranch.NOT_APPLICABLE;
        }
        if (models.stream().anyMatch(m -> m.state() == StoreTask.State.PENDING)) {
            return ModelBranch.PENDING;
        }
        boolean allProven = models.stream().allMatch(m -> m.state() == StoreTask.State.REPORTED
                && CompletionRule.problemWithUnlearning(m.lastResult()) == null);
        return allProven ? ModelBranch.REPORTED : ModelBranch.NOT_COVERED;
    }

    private boolean isProof(StoreTaskRecord t) {
        return t.store().startsWith(MODEL_PREFIX)
                ? CompletionRule.problemWithUnlearning(json.readValue(t.lastResult(), UnlearnResult.class)) == null
                : CompletionRule.problemWith(json.readValue(t.lastResult(), StoreHandlerResult.class)) == null;
    }

    private void move(UUID id, RequestStatus from, RequestStatus to, String reason, Instant now) {
        // Contract 2 bounds the event reason. Keep the full structured result on the task.
        if (reason != null && reason.codePointCount(0, reason.length()) > 4_000) {
            reason = reason.substring(0, reason.offsetByCodePoints(0, 3_997)) + "...";
        }
        RequestStateMachine.check(from, to);
        if (!repo.updateStatus(id, from, to, now)) {
            throw new IllegalStateException("Request " + id + " was not in " + from + " any more");
        }
        recordMove(id, from, to, reason, now);
        log.info("Request {}: {} -> {} ({})", id, from, to, reason);
    }

    /** History row + a contract 2 event on vd.events (through the outbox, same transaction). */
    private void recordMove(UUID id, RequestStatus from, RequestStatus to, String reason, Instant now) {
        repo.insertEvent(id, from, to, reason, now);
        RequestStatusEvent event = new RequestStatusEvent("0.1", id, from, to, now, reason);
        outbox.append(BusProperties.EVENTS_EXCHANGE, BusProperties.eventRoutingKey(to.name()),
                new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(), id + ":" + to, id,
                        BusEnvelope.Type.REQUEST_STATUS_EVENT, 1, now, event));
    }

    private static BusEnvelope<UnlearnRequest> unlearnEnvelope(UnlearnRequest request, int attempt, Instant now) {
        return new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                request.requestId() + ":" + MODEL_PREFIX + request.model(), request.requestId(),
                BusEnvelope.Type.UNLEARN_REQUEST, attempt, now, request);
    }

    private static BusEnvelope<StoreDeleteCommand> commandEnvelope(StoreDeleteCommand command, int attempt, Instant now) {
        // Same idempotency key on every attempt, new message id each time (see contract 3).
        return new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                command.requestId() + ":" + command.store(), command.requestId(),
                BusEnvelope.Type.STORE_DELETE_COMMAND, attempt, now, command);
    }

    // Called only with the request row locked. A scheduler delay must not extend the deadline.
    private boolean expireIfDue(DeletionRequestRecord request, Instant now) {
        if (!request.deadline().isAfter(now) && RequestStateMachine.canMove(request.status(), RequestStatus.EXPIRED)) {
            move(request.id(), request.status(), RequestStatus.EXPIRED, "deadline " + request.deadline() + " passed", now);
            return true;
        }
        return false;
    }
}
