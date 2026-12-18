package org.verifiabledeletion.retention;

import java.time.Instant;

/**
 * The three answers the retention engine can give.
 *
 * "sealed" means these three records are the ONLY possible kinds of RetentionDecision.
 * That lets a switch over a decision cover every case, and the compiler complains if a
 * fourth kind is ever added and someone forgot to handle it.
 */
public sealed interface RetentionDecision {

    /** No rule stops us: delete now. */
    record EraseNow() implements RetentionDecision {
    }

    /** A rule says keep it until this moment, then delete. */
    record EraseOn(Instant when, String rule) implements RetentionDecision {
    }

    /** Keep it with no end date (for example a legal hold). A human must lift the hold. */
    record Hold(String reason) implements RetentionDecision {
    }
}
