package org.verifiabledeletion.completion;

import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.contracts.UnlearnResult;
import org.verifiabledeletion.contracts.StoreHandlerResult.Outcome;
import org.verifiabledeletion.contracts.StoreHandlerResult.ScanMethod;

import java.util.ArrayList;
import java.util.List;

/**
 * Verified completion: the core guarantee of the Java side.
 *
 * A request is VERIFIED only when every store has reported AND each report is proof,
 * not just "the delete call returned OK". Concretely, per store:
 *
 *   DELETED          needs cleanupForced = true AND a real scan (method != NONE) that came back clean
 *   NOT_FOUND        needs a real scan that came back clean (we looked and nothing was there)
 *   RETAINED_SHARED  requires review: a command should contain only exclusive pieces
 *   FAILED           not accepted
 *
 * If any store is still pending, the answer is WAITING. If any store gave up or reported
 * something that is not proof, the answer is PARTIALLY_DONE with the reason.
 */
public final class CompletionRule {

    /**
     * Stores AND models. Each model is judged like a store, by {@link #problemWithUnlearning}.
     * What an unproven model does depends on the policy (see {@link UnlearningPolicy}).
     */
    public CompletionDecision evaluate(List<StoreTask> stores, List<ModelTask> models, UnlearningPolicy policy) {
        if (models.isEmpty()) {
            return evaluate(stores, ModelBranch.NOT_APPLICABLE);
        }
        List<String> modelProblems = new ArrayList<>();
        List<String> modelNotes = new ArrayList<>();
        boolean modelWaiting = false;
        for (ModelTask m : models) {
            switch (m.state()) {
                case PENDING -> modelWaiting = true;
                case GAVE_UP -> modelProblems.add("model " + m.model() + ": no acceptable unlearning result");
                case REPORTED -> {
                    String problem = problemWithUnlearning(m.lastResult());
                    if (problem == null) {
                        modelNotes.add("model " + m.model() + ": " + m.lastResult().outcome()
                                + (m.lastResult().method() == null ? "" : " by " + m.lastResult().method()) + ", checks passed");
                    } else {
                        modelProblems.add("model " + m.model() + ": " + problem);
                    }
                }
            }
        }
        ModelBranch branch = modelWaiting ? ModelBranch.PENDING
                : modelProblems.isEmpty() ? ModelBranch.REPORTED
                : policy == UnlearningPolicy.STORES_ONLY ? ModelBranch.NOT_COVERED
                : ModelBranch.REPORTED;
        CompletionDecision storesAndBranch = evaluate(stores, branch);
        if (storesAndBranch.verdict() == CompletionDecision.Verdict.WAITING) {
            return storesAndBranch;
        }
        List<String> reasons = new ArrayList<>(storesAndBranch.reasons());
        if (!modelProblems.isEmpty() && policy == UnlearningPolicy.STRICT) {
            if (storesAndBranch.verdict() == CompletionDecision.Verdict.VERIFIED) {
                reasons.clear(); // the problems decide; proven stores are not the story any more
            }
            reasons.addAll(modelProblems);
            return new CompletionDecision(CompletionDecision.Verdict.PARTIALLY_DONE, reasons);
        }
        if (storesAndBranch.verdict() == CompletionDecision.Verdict.VERIFIED) {
            reasons.addAll(modelNotes);
            if (!modelProblems.isEmpty()) {
                reasons.addAll(modelProblems.stream().map(p -> p + " (policy STORES_ONLY: not blocking)").toList());
            }
        }
        return new CompletionDecision(storesAndBranch.verdict(), reasons);
    }

    /**
     * Returns null when an unlearning result is acceptable proof, otherwise why it is not.
     * Like a store's scan: "we ran it" is not enough, at least one forgetting check must have run
     * and every check must have passed.
     */
    public static String problemWithUnlearning(UnlearnResult result) {
        if (result == null) {
            return "reported without a result";
        }
        if (result.outcome() == null) {
            return "missing unlearning outcome";
        }
        if (result.outcome() == UnlearnResult.Outcome.FAILED) {
            return "unlearning failed" + (result.error() == null ? "" : ": " + result.error());
        }
        if (result.checks() == null || result.checks().isEmpty()) {
            return result.outcome() + " but no forgetting check was run";
        }
        List<String> failed = result.checks().stream().filter(c -> !c.passed()).map(UnlearnResult.Check::name).toList();
        if (!failed.isEmpty()) {
            return result.outcome() + " but checks failed: " + String.join(", ", failed);
        }
        return null;
    }

    public CompletionDecision evaluate(List<StoreTask> tasks, ModelBranch modelBranch) {
        List<String> problems = new ArrayList<>();
        List<String> notes = new ArrayList<>();
        boolean waiting = false;

        for (StoreTask task : tasks) {
            switch (task.state()) {
                case PENDING -> waiting = true;
                case GAVE_UP -> problems.add(task.store() + ": retries exhausted, no proof");
                case REPORTED -> {
                    String problem = task.lastResult() != null && !task.store().equals(task.lastResult().store())
                            ? "proof belongs to another store" : problemWith(task.lastResult());
                    if (problem == null) {
                        notes.add(task.store() + ": " + task.lastResult().outcome() + ", proven");
                    } else {
                        problems.add(task.store() + ": " + problem);
                    }
                }
            }
        }

        switch (modelBranch) {
            case PENDING -> waiting = true;
            case NOT_COVERED -> notes.add("model: not covered by the ML side; stores only");
            case REPORTED -> notes.add("model: reported by the ML worker");
            case NOT_APPLICABLE -> { }
        }

        if (waiting) {
            return new CompletionDecision(CompletionDecision.Verdict.WAITING, List.of());
        }
        if (!problems.isEmpty()) {
            return new CompletionDecision(CompletionDecision.Verdict.PARTIALLY_DONE, problems);
        }
        return new CompletionDecision(CompletionDecision.Verdict.VERIFIED, notes);
    }

    /** Returns null when the result is acceptable proof, otherwise why it is not. */
    public static String problemWith(StoreHandlerResult result) {
        if (result == null) {
            return "reported without a result";
        }
        Outcome outcome = result.outcome();
        StoreHandlerResult.Scan scan = result.scan();
        if (outcome == null) {
            return "missing store outcome";
        }
        if (scan != null && scan.clean() && scan.locationsFound() != null && !scan.locationsFound().isEmpty()) {
            return "scan claims clean but reports remaining locations";
        }
        boolean realScan = scan != null && scan.method() != null && scan.method() != ScanMethod.NONE;
        boolean scanClean = scan != null && scan.clean() && realScan;
        return switch (outcome) {
            case RETAINED_SHARED -> "handler reports shared ownership for an exclusive target";
            case FAILED -> "handler failed" + (result.error() == null ? "" : ": " + result.error());
            case NOT_FOUND -> scanClean ? null : "nothing deleted and no clean scan to prove absence";
            case DELETED -> {
                if (!result.cleanupForced()) {
                    yield "deleted but physical cleanup was not forced";
                }
                if (!realScan) {
                    yield "deleted but never scanned";
                }
                if (!scanClean) {
                    yield "scan still found the data at " + scan.locationsFound();
                }
                yield null;
            }
        };
    }
}
