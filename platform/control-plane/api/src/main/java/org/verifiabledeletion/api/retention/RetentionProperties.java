package org.verifiabledeletion.api.retention;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;
import java.util.List;
import java.util.Map;

/**
 * Settings under "vd.retention". OFF by default: until the team agrees on the rules (DPDP Rules,
 * legal holds), every piece is deleted as before. See docs/java1/retention.md.
 *
 * @param enabled   false = ignore everything below
 * @param rules     one row per data type: keep it for keepFor after the request, or hold it with no end
 * @param dataTypes which pieces belong to which data type. Key "store/KIND", "store" or "KIND"
 *                  (most specific wins), value the data type. A piece that matches nothing is
 *                  "unclassified" and, having no rule, is deleted at once.
 */
@ConfigurationProperties("vd.retention")
public record RetentionProperties(boolean enabled, List<Rule> rules, Map<String, String> dataTypes) {

    public RetentionProperties {
        rules = rules == null ? List.of() : List.copyOf(rules);
        dataTypes = dataTypes == null ? Map.of() : Map.copyOf(dataTypes);
    }

    /**
     * @param keepFor how long after the request the data must be kept; leave empty for a hold
     * @param hold    true = keep with no end date until a person removes the rule
     * @param source  where the rule comes from (law and section, or "legal hold: case 123")
     */
    public record Rule(String dataType, Duration keepFor, boolean hold, String source) {
    }
}
