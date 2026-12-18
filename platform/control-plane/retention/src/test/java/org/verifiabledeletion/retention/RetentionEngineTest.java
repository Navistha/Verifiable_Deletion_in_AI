package org.verifiabledeletion.retention;

import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class RetentionEngineTest {

    private static final Instant REQUESTED = Instant.parse("2026-01-01T00:00:00Z");
    private static final List<RetentionRule> RULES = List.of(
            RetentionRule.keep("access-log", Duration.ofDays(365), "placeholder: check DPDP Rules"),
            RetentionRule.holdIndefinitely("legal-hold", "court order (synthetic)"));

    private static RetentionEngine engineAt(String now) {
        return new RetentionEngine(RULES, Clock.fixed(Instant.parse(now), ZoneOffset.UTC));
    }

    @Test
    void dataWithNoRuleIsErasedNow() {
        assertThat(engineAt("2026-01-01T00:00:00Z").decide("chat-message", REQUESTED))
                .isInstanceOf(RetentionDecision.EraseNow.class);
    }

    @Test
    void ruledDataIsHeldUntilItsDate() {
        RetentionDecision decision = engineAt("2026-06-01T00:00:00Z").decide("access-log", REQUESTED);
        assertThat(decision).isEqualTo(new RetentionDecision.EraseOn(
                Instant.parse("2027-01-01T00:00:00Z"), "placeholder: check DPDP Rules"));
    }

    @Test
    void ruledDataIsErasedOnceItsDateHasPassed() {
        // The fake clock jumps a year ahead instantly.
        assertThat(engineAt("2027-01-01T00:00:00Z").decide("access-log", REQUESTED))
                .isInstanceOf(RetentionDecision.EraseNow.class);
    }

    @Test
    void legalHoldNeverExpiresByItself() {
        assertThat(engineAt("2099-01-01T00:00:00Z").decide("legal-hold", REQUESTED))
                .isInstanceOf(RetentionDecision.Hold.class);
    }
}
