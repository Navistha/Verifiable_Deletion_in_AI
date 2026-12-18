package org.verifiabledeletion.bus;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;
import java.util.List;

/**
 * Settings read from application.yml under "vd.bus". A record works here: Spring fills
 * the constructor from the YAML keys (stores, max-attempts, first-retry-after, ...).
 *
 * @param stores          one queue is declared per store name, e.g. vd.store.postgres
 * @param maxAttempts     how many times a store is asked before we give up on it
 * @param firstRetryAfter wait before the 2nd attempt; it doubles every attempt (exponential backoff)
 * @param relayBatchSize  how many outbox rows the relay publishes per tick
 * @param outboxRetention how long published outbox rows are kept (for debugging) before being purged
 */
@ConfigurationProperties("vd.bus")
public record BusProperties(List<String> stores, int maxAttempts, Duration firstRetryAfter, int relayBatchSize,
                            Duration outboxRetention) {

    public static final String COMMANDS_EXCHANGE = "vd.commands";
    public static final String RESULTS_EXCHANGE = "vd.results";
    public static final String RESULTS_QUEUE = "vd.results.store";
    public static final String RESULTS_ROUTING_KEY = "store-result";
    public static final String DEAD_LETTER_EXCHANGE = "vd.dlx";
    public static final String DEAD_LETTER_QUEUE = "vd.dead";
    public static final String UNROUTABLE_EXCHANGE = "vd.unroutable";
    public static final String UNROUTABLE_QUEUE = "vd.unroutable";
    /** Topic exchange for request status events (contract 2). Routing key: request.&lt;STATUS&gt;. */
    public static final String EVENTS_EXCHANGE = "vd.events";
    /** Unlearning (contract 7 proposal): requests to the ML worker, results back on vd.results. */
    public static final String ML_EXCHANGE = "vd.ml";
    public static final String ML_QUEUE = "vd.ml.unlearn";
    public static final String ML_ROUTING_KEY = "unlearn";
    public static final String UNLEARN_RESULT_ROUTING_KEY = "unlearn-result";

    public BusProperties {
        stores = stores == null ? List.of() : List.copyOf(stores);
        if (maxAttempts < 1) {
            maxAttempts = 5;
        }
        if (firstRetryAfter == null) {
            firstRetryAfter = Duration.ofSeconds(30);
        }
        if (relayBatchSize < 1) {
            relayBatchSize = 50;
        }
        if (outboxRetention == null) {
            outboxRetention = Duration.ofDays(7);
        }
    }

    public boolean hasStore(String store) {
        return stores.contains(store);
    }

    public static String eventRoutingKey(String status) {
        return "request." + status;
    }

    public static String storeQueue(String store) {
        return "vd.store." + store;
    }

    public static String storeRoutingKey(String store) {
        return "store." + store;
    }

    /** Backoff before attempt number {@code nextAttempt} (2, 3, ...): first, 2x first, 4x first ... */
    public Duration backoffBefore(int nextAttempt) {
        int doublings = Math.max(0, nextAttempt - 2);
        return firstRetryAfter.multipliedBy(1L << Math.min(doublings, 10));
    }

    /** Used by @RabbitListener in the stub handlers: every store queue name. */
    public String[] storeQueueNames() {
        return stores.stream().map(BusProperties::storeQueue).toArray(String[]::new);
    }
}
