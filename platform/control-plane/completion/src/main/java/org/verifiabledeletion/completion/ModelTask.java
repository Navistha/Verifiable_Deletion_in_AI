package org.verifiabledeletion.completion;

import org.verifiabledeletion.contracts.UnlearnResult;

/**
 * What we know about one model for one deletion request (the unlearning side).
 * Same three states as a store task.
 *
 * @param model      the model name (the "store" of its MODEL_SHARD pieces)
 * @param state      PENDING until a result arrives or retries run out
 * @param lastResult the ML worker's latest report, or null if none yet
 */
public record ModelTask(String model, StoreTask.State state, UnlearnResult lastResult) {
}
