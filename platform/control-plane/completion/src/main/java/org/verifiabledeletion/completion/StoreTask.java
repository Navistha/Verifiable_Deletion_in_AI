package org.verifiabledeletion.completion;

import org.verifiabledeletion.contracts.StoreHandlerResult;

/**
 * What we know about one store for one deletion request.
 *
 * @param store       store name, e.g. "postgres"
 * @param state       PENDING until a result arrives or retries run out
 * @param lastResult  the handler's latest report, or null if none yet
 */
public record StoreTask(String store, State state, StoreHandlerResult lastResult) {

    public enum State { PENDING, REPORTED, GAVE_UP }
}
