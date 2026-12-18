package org.verifiabledeletion.bus;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.verifiabledeletion.contracts.BusEnvelope;
import tools.jackson.databind.json.JsonMapper;

/**
 * Saves an outgoing message in the outbox table. MANDATORY propagation means: this must be
 * called inside a transaction that is already open (the caller's). If someone calls it
 * outside one, Spring throws instead of silently breaking the "both or neither" guarantee.
 */
public class OutboxWriter {

    private final JdbcClient jdbc;
    private final JsonMapper json;

    public OutboxWriter(JdbcClient jdbc, JsonMapper json) {
        this.jdbc = jdbc;
        this.json = json;
    }

    @Transactional(propagation = Propagation.MANDATORY)
    public void append(String exchange, String routingKey, BusEnvelope<?> envelope) {
        jdbc.sql("""
                        insert into outbox_message (exchange, routing_key, message_id, payload)
                        values (:exchange, :key, :mid, :payload)
                        """)
                .param("exchange", exchange)
                .param("key", routingKey)
                .param("mid", envelope.messageId())
                .param("payload", json.writeValueAsString(envelope))
                .update();
    }
}
