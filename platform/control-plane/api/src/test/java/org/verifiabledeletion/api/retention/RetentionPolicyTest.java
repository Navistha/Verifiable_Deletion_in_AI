package org.verifiabledeletion.api.retention;

import org.junit.jupiter.api.Test;
import org.verifiabledeletion.lineage.LineageEntry;
import org.verifiabledeletion.lineage.PieceKind;
import org.verifiabledeletion.retention.RetentionDecision;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class RetentionPolicyTest {

    private static final Clock CLOCK = Clock.systemUTC();
    private static final List<RetentionProperties.Rule> RULES = List.of(
            new RetentionProperties.Rule("logs", Duration.ofDays(30), false, "policy"),
            new RetentionProperties.Rule("legal", null, true, "court"));

    private static LineageEntry piece(PieceKind kind, String store) {
        return new LineageEntry(1, kind, store, "x", null, 1);
    }

    @Test
    void mostSpecificDataTypeMappingWins() {
        RetentionPolicy policy = new RetentionPolicy(new RetentionProperties(true, RULES,
                Map.of("postgres/ROW", "legal", "postgres", "logs", "CACHE_ENTRY", "logs")), CLOCK);

        assertThat(policy.dataType(piece(PieceKind.ROW, "postgres"))).isEqualTo("legal");
        assertThat(policy.dataType(piece(PieceKind.CHUNK, "postgres"))).isEqualTo("logs");
        assertThat(policy.dataType(piece(PieceKind.CACHE_ENTRY, "redis"))).isEqualTo("logs");
        assertThat(policy.dataType(piece(PieceKind.DOCUMENT, "minio"))).isEqualTo(RetentionPolicy.UNCLASSIFIED);
    }

    @Test
    void switchedOffMeansEverythingIsDeletedNow() {
        RetentionPolicy policy = new RetentionPolicy(new RetentionProperties(false, RULES, Map.of("minio", "legal")), CLOCK);

        assertThat(policy.decide(piece(PieceKind.DOCUMENT, "minio"), Instant.now()))
                .isInstanceOf(RetentionDecision.EraseNow.class);
    }

    @Test
    void contradictoryOrDuplicateRulesStopTheApp() {
        assertThatThrownBy(() -> new RetentionPolicy(new RetentionProperties(true,
                List.of(new RetentionProperties.Rule("a", Duration.ofDays(1), true, null)), null), CLOCK))
                .hasMessageContaining("exactly one of keep-for or hold");
        assertThatThrownBy(() -> new RetentionPolicy(new RetentionProperties(true,
                List.of(new RetentionProperties.Rule("a", null, false, null)), null), CLOCK))
                .hasMessageContaining("exactly one of keep-for or hold");
        assertThatThrownBy(() -> new RetentionPolicy(new RetentionProperties(true,
                List.of(RULES.getFirst(), RULES.getFirst()), null), CLOCK))
                .hasMessageContaining("appears twice");
    }
}
