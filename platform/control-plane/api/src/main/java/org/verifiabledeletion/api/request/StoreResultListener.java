package org.verifiabledeletion.api.request;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.stereotype.Component;
import org.verifiabledeletion.bus.BusProperties;

import java.nio.charset.StandardCharsets;

/**
 * Receives every handler's report from the vd.results.store queue.
 *
 * Two kinds of failure, handled differently:
 *
 *   1. The message itself is bad (breaks a contract, unknown request, wrong store...).
 *      DeletionService throws {@link RejectedMessageException}. Retrying cannot help, so we
 *      copy the message to the dead-letter exchange at once, with the reason in the header
 *      "x-vd-reject-reason", and acknowledge the original. A person can read vd.dead and see why.
 *
 *   2. Something around us failed (database down, deadlock...). Any other exception.
 *      Spring retries the message a few times in-process (spring.rabbitmq.listener.simple.retry
 *      in application.yml), then rejects it. The queue has a dead-letter exchange and
 *      requeue-on-reject is off, so RabbitMQ moves it to vd.dead instead of looping forever.
 */
@Component
public class StoreResultListener {

    public static final String REJECT_REASON_HEADER = "x-vd-reject-reason";
    private static final Logger log = LoggerFactory.getLogger(StoreResultListener.class);

    private final DeletionService deletions;
    private final RabbitTemplate rabbit;

    public StoreResultListener(DeletionService deletions, RabbitTemplate rabbit) {
        this.deletions = deletions;
        this.rabbit = rabbit;
    }

    @RabbitListener(queues = BusProperties.RESULTS_QUEUE)
    public void onMessage(Message message) {
        try {
            deletions.onResult(new String(message.getBody(), StandardCharsets.UTF_8));
        } catch (RejectedMessageException e) {
            log.warn("Result message rejected, sent to {}: {}", BusProperties.DEAD_LETTER_QUEUE, e.getMessage());
            Message dead = MessageBuilder.fromMessage(message)
                    .setHeader(REJECT_REASON_HEADER, truncate(e.getMessage()))
                    .build();
            // If this send fails it throws, and case 2 above takes over: the message is not lost.
            rabbit.send(BusProperties.DEAD_LETTER_EXCHANGE, "", dead);
        }
    }

    private static String truncate(String reason) {
        String r = reason == null ? "rejected" : reason;
        return r.length() <= 2000 ? r : r.substring(0, 2000) + "...";
    }
}
