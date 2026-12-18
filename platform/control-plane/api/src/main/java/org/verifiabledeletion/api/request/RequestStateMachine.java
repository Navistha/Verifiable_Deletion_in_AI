package org.verifiabledeletion.api.request;

import org.verifiabledeletion.contracts.RequestStatus;

import java.util.EnumMap;
import java.util.EnumSet;
import java.util.Map;
import java.util.Set;

import static org.verifiabledeletion.contracts.RequestStatus.*;

/**
 * The allowed moves between request states. Anything not listed here is a bug, and
 * {@link #check} throws instead of letting the request reach an impossible state.
 *
 *   RECEIVED       -> FANNED_OUT      commands for every store are queued
 *   RECEIVED       -> VERIFIED        the lineage graph had nothing for this subject
 *   RECEIVED       -> FAILED          could not even plan (unexpected error)
 *   FANNED_OUT     -> VERIFIED        every store proved its deletion
 *   FANNED_OUT     -> PARTIALLY_DONE  some store gave up or reported something that is not proof
 *   FANNED_OUT     -> EXPIRED         the deadline passed first
 *   PARTIALLY_DONE -> VERIFIED        after a human fixed the store and it was retried
 *   PARTIALLY_DONE -> FAILED          a human closed it as failed
 *   PARTIALLY_DONE -> EXPIRED         the deadline passed
 *
 * VERIFIED, FAILED and EXPIRED are terminal: nothing leaves them.
 * The same table, as a diagram, is in docs/java1/state-machine.md.
 */
public final class RequestStateMachine {

    private static final Map<RequestStatus, Set<RequestStatus>> ALLOWED = new EnumMap<>(RequestStatus.class);

    static {
        ALLOWED.put(RECEIVED, EnumSet.of(FANNED_OUT, VERIFIED, FAILED));
        ALLOWED.put(FANNED_OUT, EnumSet.of(VERIFIED, PARTIALLY_DONE, EXPIRED));
        ALLOWED.put(PARTIALLY_DONE, EnumSet.of(VERIFIED, FAILED, EXPIRED));
        ALLOWED.put(VERIFIED, EnumSet.noneOf(RequestStatus.class));
        ALLOWED.put(FAILED, EnumSet.noneOf(RequestStatus.class));
        ALLOWED.put(EXPIRED, EnumSet.noneOf(RequestStatus.class));
    }

    private RequestStateMachine() {
    }

    public static boolean isTerminal(RequestStatus status) {
        return ALLOWED.get(status).isEmpty();
    }

    public static boolean canMove(RequestStatus from, RequestStatus to) {
        return ALLOWED.get(from).contains(to);
    }

    public static void check(RequestStatus from, RequestStatus to) {
        if (!canMove(from, to)) {
            throw new IllegalStateException("Illegal request state change " + from + " -> " + to);
        }
    }
}
