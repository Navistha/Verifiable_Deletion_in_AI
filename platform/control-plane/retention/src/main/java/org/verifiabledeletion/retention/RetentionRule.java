package org.verifiabledeletion.retention;

import java.time.Duration;
import java.util.Objects;

/**
 * One row of the retention rule table: "data of this type must be kept for this long
 * after the deletion request". A null keepFor means an indefinite hold.
 *
 * Example rows (numbers are placeholders until someone reads the actual DPDP Rules text):
 *   access-log      keep 365 days
 *   chat-message    keep 0 days   (erase now)
 *   legal-hold      keep forever  (Hold)
 */
public record RetentionRule(String dataType, Duration keepFor, String source) {

    public RetentionRule {
        Objects.requireNonNull(dataType, "dataType");
        if (keepFor != null && keepFor.isNegative()) {
            throw new IllegalArgumentException("keepFor must not be negative");
        }
    }

    public static RetentionRule keep(String dataType, Duration keepFor, String source) {
        return new RetentionRule(dataType, keepFor, source);
    }

    public static RetentionRule holdIndefinitely(String dataType, String source) {
        return new RetentionRule(dataType, null, source);
    }

    public boolean isIndefiniteHold() {
        return keepFor == null;
    }
}
