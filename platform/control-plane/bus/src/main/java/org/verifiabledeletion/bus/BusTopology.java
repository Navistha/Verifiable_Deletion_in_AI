package org.verifiabledeletion.bus;

import org.springframework.amqp.core.Binding;
import org.springframework.amqp.core.BindingBuilder;
import org.springframework.amqp.core.Declarable;
import org.springframework.amqp.core.Declarables;
import org.springframework.amqp.core.DirectExchange;
import org.springframework.amqp.core.ExchangeBuilder;
import org.springframework.amqp.core.FanoutExchange;
import org.springframework.amqp.core.Queue;
import org.springframework.amqp.core.QueueBuilder;
import org.springframework.amqp.core.TopicExchange;

import java.util.ArrayList;
import java.util.List;

import static org.verifiabledeletion.bus.BusProperties.*;

/**
 * Builds the RabbitMQ layout. Spring declares all of it on the broker at startup
 * (declaring something that already exists with the same settings is a no-op).
 *
 *   vd.commands (topic) --store.postgres--> vd.store.postgres --> java2's postgres handler
 *                       --store.redis-----> vd.store.redis    --> java2's redis handler
 *                       --(no match)------> vd.unroutable     (alternate exchange: never silently dropped)
 *
 *   vd.results (direct) --store-result----> vd.results.store  --> our StoreResultListener
 *
 *   any queue: message rejected after its retries --> vd.dlx --> vd.dead  (dead-letter queue)
 *
 *   vd.ml (direct) --unlearn--> vd.ml.unlearn  --> ml3's worker (contract 7 proposal)
 *   vd.results --unlearn-result--> vd.results.store (same listener; dispatched on envelope type)
 *
 *   vd.events (topic) --request.VERIFIED, request.FANNED_OUT, ...--> whoever binds a queue
 *                     (java2's dashboard). Nobody bound = the event is simply not kept.
 */
public final class BusTopology {

    private BusTopology() {
    }

    public static Declarables declarables(BusProperties props) {
        List<Declarable> all = new ArrayList<>();

        FanoutExchange deadLetterExchange = new FanoutExchange(DEAD_LETTER_EXCHANGE);
        Queue deadLetterQueue = QueueBuilder.durable(DEAD_LETTER_QUEUE).build();
        all.add(deadLetterExchange);
        all.add(deadLetterQueue);
        all.add(BindingBuilder.bind(deadLetterQueue).to(deadLetterExchange));

        FanoutExchange unroutableExchange = new FanoutExchange(UNROUTABLE_EXCHANGE);
        Queue unroutableQueue = QueueBuilder.durable(UNROUTABLE_QUEUE).build();
        all.add(unroutableExchange);
        all.add(unroutableQueue);
        all.add(BindingBuilder.bind(unroutableQueue).to(unroutableExchange));

        TopicExchange commands = ExchangeBuilder.topicExchange(COMMANDS_EXCHANGE)
                .durable(true)
                .alternate(UNROUTABLE_EXCHANGE)
                .build();
        all.add(commands);
        for (String store : props.stores()) {
            Queue queue = QueueBuilder.durable(storeQueue(store)).deadLetterExchange(DEAD_LETTER_EXCHANGE).build();
            Binding binding = BindingBuilder.bind(queue).to(commands).with(storeRoutingKey(store));
            all.add(queue);
            all.add(binding);
        }

        all.add(ExchangeBuilder.topicExchange(EVENTS_EXCHANGE).durable(true).build());

        DirectExchange results = ExchangeBuilder.directExchange(RESULTS_EXCHANGE).durable(true).build();
        Queue resultsQueue = QueueBuilder.durable(RESULTS_QUEUE).deadLetterExchange(DEAD_LETTER_EXCHANGE).build();
        all.add(results);
        all.add(resultsQueue);
        all.add(BindingBuilder.bind(resultsQueue).to(results).with(RESULTS_ROUTING_KEY));
        all.add(BindingBuilder.bind(resultsQueue).to(results).with(UNLEARN_RESULT_ROUTING_KEY));

        DirectExchange ml = ExchangeBuilder.directExchange(ML_EXCHANGE).durable(true).alternate(UNROUTABLE_EXCHANGE).build();
        Queue mlQueue = QueueBuilder.durable(ML_QUEUE).deadLetterExchange(DEAD_LETTER_EXCHANGE).build();
        all.add(ml);
        all.add(mlQueue);
        all.add(BindingBuilder.bind(mlQueue).to(ml).with(ML_ROUTING_KEY));

        return new Declarables(all);
    }
}
