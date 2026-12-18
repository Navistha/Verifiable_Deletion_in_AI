package org.verifiabledeletion.retention;

import java.time.Clock;
import java.time.Instant;
import java.util.Collection;
import java.util.Map;
import java.util.function.Function;
import java.util.stream.Collectors;

/**
 * Answers "may we delete this data type now?" for a deletion request.
 *
 * It is a pure function of (data type, request time, rule table, current time).
 * The current time comes from a {@link Clock} we are given, never from Instant.now()
 * directly. In tests we pass a fixed clock, so "a year later" takes no real time.
 */
public final class RetentionEngine {

    private final Map<String, RetentionRule> rulesByType;
    private final Clock clock;

    public RetentionEngine(Collection<RetentionRule> rules, Clock clock) {
        this.rulesByType = rules.stream()
                .collect(Collectors.toUnmodifiableMap(RetentionRule::dataType, Function.identity()));
        this.clock = clock;
    }

    public RetentionDecision decide(String dataType, Instant requestedAt) {
        RetentionRule rule = rulesByType.get(dataType);
        if (rule == null) {
            return new RetentionDecision.EraseNow();
        }
        if (rule.isIndefiniteHold()) {
            return new RetentionDecision.Hold(rule.source());
        }
        Instant eraseAt = requestedAt.plus(rule.keepFor());
        if (!clock.instant().isBefore(eraseAt)) {
            return new RetentionDecision.EraseNow();
        }
        return new RetentionDecision.EraseOn(eraseAt, rule.source());
    }
}
