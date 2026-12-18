package org.verifiabledeletion.bus;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.UUID;

/**
 * Background job: copies unpublished outbox rows to RabbitMQ.
 *
 * For each row it publishes, then waits for the broker's "confirm" (RabbitMQ saying "I have
 * it"). Only then is the row marked published. If the broker is down, the exception rolls the
 * transaction back, the rows stay unpublished, and the next tick tries again.
 *
 * "for update skip locked" lets two copies of the app run the relay at once without both
 * sending the same row.
 */
public class OutboxRelay {

    private static final Logger log = LoggerFactory.getLogger(OutboxRelay.class);
    private static final Duration CONFIRM_TIMEOUT = Duration.ofSeconds(5);

    private final JdbcClient jdbc;
    private final RabbitTemplate rabbit;
    private final BusProperties props;

    public OutboxRelay(JdbcClient jdbc, RabbitTemplate rabbit, BusProperties props) {
        this.jdbc = jdbc;
        this.rabbit = rabbit;
        this.props = props;
    }

    private record Row(long id, String exchange, String routingKey, UUID messageId, String payload) {
    }

    @Scheduled(fixedDelayString = "${vd.bus.relay-interval:500ms}")
    @Transactional
    public int publishPending() {
        List<Row> rows = jdbc.sql("""
                        select id, exchange, routing_key, message_id, payload
                        from outbox_message
                        where published_at is null
                        order by id
                        limit :n
                        for update skip locked
                        """)
                .param("n", props.relayBatchSize())
                .query(Row.class)
                .list();
        if (rows.isEmpty()) {
            return 0;
        }
        rabbit.invoke(ops -> {
            for (Row row : rows) {
                Message message = MessageBuilder.withBody(row.payload().getBytes(StandardCharsets.UTF_8))
                        .setContentType("application/json")
                        .setMessageId(row.messageId().toString())
                        .setDeliveryMode(MessageDeliveryMode.PERSISTENT)
                        .build();
                ops.send(row.exchange(), row.routingKey(), message);
            }
            ops.waitForConfirmsOrDie(CONFIRM_TIMEOUT.toMillis());
            return null;
        });
        jdbc.sql("update outbox_message set published_at = now() where id in (:ids)")
                .param("ids", rows.stream().map(Row::id).toList())
                .update();
        log.debug("Published {} outbox message(s)", rows.size());
        return rows.size();
    }

    /** Deletes published rows older than vd.bus.outbox-retention, so the table does not grow forever. */
    @Scheduled(fixedDelayString = "${vd.bus.outbox-purge-interval:1h}")
    @Transactional
    public int purgePublished() {
        return jdbc.sql("delete from outbox_message where published_at < :cutoff")
                .param("cutoff", java.sql.Timestamp.from(java.time.Instant.now().minus(props.outboxRetention())))
                .update();
    }
}
