package org.verifiabledeletion.api;

import java.time.*;
import java.util.*;
import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.*;
import org.verifiabledeletion.retention.*;
import org.verifiabledeletion.completion.*;
import org.verifiabledeletion.contracts.*;
import org.verifiabledeletion.lineage.*;
import org.verifiabledeletion.api.request.RequestStateMachine;

class BoundaryTest {

    @Test
    void allTerminalTransitionsBlocked() {
        for (var t : List.of(RequestStatus.EXPIRED, RequestStatus.VERIFIED, RequestStatus.FAILED))
            for (var u : RequestStatus.values()) assertThat(RequestStateMachine.canMove(t, u)).isFalse();
    }

    @Test
    void proofTruthTable() {
        var flags = List.of(true, false);
        var outcomes = List.of(StoreHandlerResult.Outcome.DELETED, StoreHandlerResult.Outcome.NOT_FOUND,
                StoreHandlerResult.Outcome.FAILED);
        for (var result : outcomes) {
            for (var method : StoreHandlerResult.ScanMethod.values()) {
                for (boolean forced : flags) {
                    for (boolean clean : flags) {
                        for (boolean any : flags) {
                            var scan = new StoreHandlerResult.Scan(method, clean, any ? List.of("survivor") : List.of());
                            var report = new StoreHandlerResult(UUID.randomUUID(), "postgres", result, forced, scan, null, null);
                            boolean expected = clean && !any && method != StoreHandlerResult.ScanMethod.NONE
                                    && (result == StoreHandlerResult.Outcome.NOT_FOUND
                                    || result == StoreHandlerResult.Outcome.DELETED && forced);
                            assertThat(CompletionRule.problemWith(report) == null).as(report.toString()).isEqualTo(expected);
                        }
                    }
                }
            }
        }
    }

    @Test
    void pendingPrecedesFailedRegardlessOfOrder() {
        var tasks = List.of(new StoreTask("a", StoreTask.State.PENDING, null), new StoreTask("b", StoreTask.State.GAVE_UP, null));
        for (var l : List.of(tasks, tasks.reversed())) assertThat(new CompletionRule().evaluate(l, ModelBranch.NOT_APPLICABLE).verdict()).isEqualTo(CompletionDecision.Verdict.WAITING);
    }

    @Test
    void exactRetentionBoundary() {
        var t = Instant.parse("2026-12-01T00:00:00Z");
        var rules = List.of(RetentionRule.keep("a", Duration.ofDays(1), "test"));
        var end = t.plus(Duration.ofDays(1));
        assertThat(new RetentionEngine(rules, Clock.fixed(end.minusNanos(1), ZoneOffset.UTC)).decide("a", t)).isInstanceOf(RetentionDecision.EraseOn.class);
        assertThat(new RetentionEngine(rules, Clock.fixed(end, ZoneOffset.UTC)).decide("a", t)).isInstanceOf(RetentionDecision.EraseNow.class);
    }

    @Test
    void negativeRetentionCannotBeConfigured() {
        assertThatThrownBy(()->RetentionRule.keep("a", Duration.ofSeconds(-1), "x")).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void pseudonymsDependOnKeyAndSubject() {
        var a = new Pseudonymizer("foo-bar-123456789");
        var b = new Pseudonymizer("foo-bar-123456788");
        assertThat(a.pseudonym("alice")).matches("[0-9a-f]{64}").isEqualTo(a.pseudonym("alice")).isNotEqualTo(b.pseudonym("alice")).isNotEqualTo(a.pseudonym("bob"));
    }

    @Test
    void weakPseudonymKeyRejected() {
        assertThatThrownBy(()->new Pseudonymizer("short")).isInstanceOf(IllegalArgumentException.class);
    }
}
