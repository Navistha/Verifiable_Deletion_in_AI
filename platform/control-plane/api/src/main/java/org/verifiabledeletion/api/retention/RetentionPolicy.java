package org.verifiabledeletion.api.retention;

import org.springframework.stereotype.Component;
import org.verifiabledeletion.lineage.LineageEntry;
import org.verifiabledeletion.retention.RetentionDecision;
import org.verifiabledeletion.retention.RetentionEngine;
import org.verifiabledeletion.retention.RetentionRule;

import java.time.Clock;
import java.time.Instant;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Connects the plain-Java retention engine to lineage pieces: works out each piece's data type
 * from vd.retention.data-types and asks the engine whether it may be deleted now.
 *
 * Bad configuration stops the app at startup (a rule that is both a hold and a period, a rule
 * with neither, the same data type twice), because a wrong retention table silently deletes
 * data that must be kept, or keeps data that must be deleted.
 */
@Component
public class RetentionPolicy {

    public static final String UNCLASSIFIED = "unclassified";

    private final RetentionProperties props;
    private final RetentionEngine engine;

    public RetentionPolicy(RetentionProperties props, Clock clock) {
        this.props = props;
        this.engine = new RetentionEngine(toRules(props.rules()), clock);
    }

    public boolean enabled() {
        return props.enabled();
    }

    public String dataType(LineageEntry piece) {
        String exact = props.dataTypes().get(piece.store() + "/" + piece.kind().name());
        if (exact != null) {
            return exact;
        }
        String byStore = props.dataTypes().get(piece.store());
        if (byStore != null) {
            return byStore;
        }
        return props.dataTypes().getOrDefault(piece.kind().name(), UNCLASSIFIED);
    }

    /** EraseNow when retention is off. {@code basis} is when the retention period started. */
    public RetentionDecision decide(LineageEntry piece, Instant basis) {
        if (!props.enabled()) {
            return new RetentionDecision.EraseNow();
        }
        return engine.decide(dataType(piece), basis);
    }

    private static List<RetentionRule> toRules(List<RetentionProperties.Rule> rules) {
        Set<String> seen = new HashSet<>();
        return rules.stream().map(r -> {
            if (r.dataType() == null || r.dataType().isBlank()) {
                throw new IllegalStateException("vd.retention.rules: a rule has no data-type");
            }
            if (!seen.add(r.dataType())) {
                throw new IllegalStateException("vd.retention.rules: data type '" + r.dataType() + "' appears twice");
            }
            if (r.hold() == (r.keepFor() != null)) {
                throw new IllegalStateException("vd.retention.rules: '" + r.dataType()
                        + "' must have exactly one of keep-for or hold: true");
            }
            String source = r.source() == null ? "no source given" : r.source();
            return r.hold() ? RetentionRule.holdIndefinitely(r.dataType(), source)
                    : RetentionRule.keep(r.dataType(), r.keepFor(), source);
        }).toList();
    }
}
