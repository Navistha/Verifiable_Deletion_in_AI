package org.verifiabledeletion.api.stub;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.rabbit.annotation.RabbitListenerConfigurer;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.amqp.rabbit.listener.RabbitListenerEndpointRegistrar;
import org.springframework.amqp.rabbit.config.SimpleRabbitListenerEndpoint;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Profile;
import org.verifiabledeletion.bus.BusProperties;
import org.verifiabledeletion.contracts.BusEnvelope;
import org.verifiabledeletion.contracts.Contract;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.contracts.StoreDeleteCommand;
import org.verifiabledeletion.contracts.StoreHandlerResult;
import org.verifiabledeletion.contracts.UnlearnRequest;
import org.verifiabledeletion.contracts.UnlearnResult;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.json.JsonMapper;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

/**
 * PRETEND store handlers, active only with the "stub-handlers" profile. They stand in for
 * Mahi's real handlers so the control plane can be run and tested end to end today
 * (gate 1: "one fake request runs through the stubs end to end").
 *
 * For every command they validate it against contracts 3 and 3a (so a broken command
 * fails loudly), then reply DELETED with a clean scan, unless the store is listed in
 * vd.stub.failing-stores (reply FAILED) or vd.stub.silent-stores (never reply).
 *
 * A pretend ML worker does the same for contract 7 on vd.ml.unlearn: it replies UNLEARNED with
 * passing checks, FAILED for vd.stub.failing-models, or UNLEARNED with a failing check for
 * vd.stub.leaky-models (the case a real model can produce: it ran, but the data is not forgotten).
 *
 * Never enable this profile in a real run: it claims deletions that did not happen.
 */
@Configuration(proxyBeanMethods = false)
@Profile("stub-handlers")
public class StubStoreHandlers implements RabbitListenerConfigurer {

    private static final Logger log = LoggerFactory.getLogger(StubStoreHandlers.class);
    private static final TypeReference<BusEnvelope<StoreDeleteCommand>> COMMAND_ENVELOPE = new TypeReference<>() {
    };
    private static final TypeReference<BusEnvelope<UnlearnRequest>> UNLEARN_ENVELOPE = new TypeReference<>() {
    };

    private final BusProperties busProps;
    private final StubProperties stubProps;
    private final RabbitTemplate rabbit;
    private final JsonMapper json;
    private final ContractValidator validator;

    public StubStoreHandlers(BusProperties busProps, StubProperties stubProps, RabbitTemplate rabbit,
                             JsonMapper json, ContractValidator validator) {
        this.busProps = busProps;
        this.stubProps = stubProps;
        this.rabbit = rabbit;
        this.json = json;
        this.validator = validator;
    }

    @Override
    public void configureRabbitListeners(RabbitListenerEndpointRegistrar registrar) {
        SimpleRabbitListenerEndpoint endpoint = new SimpleRabbitListenerEndpoint();
        endpoint.setId("stub-store-handlers");
        endpoint.setQueueNames(busProps.storeQueueNames());
        endpoint.setMessageListener(this::handle);
        registrar.registerEndpoint(endpoint);

        SimpleRabbitListenerEndpoint ml = new SimpleRabbitListenerEndpoint();
        ml.setId("stub-ml-worker");
        ml.setQueueNames(BusProperties.ML_QUEUE);
        ml.setMessageListener(this::unlearn);
        registrar.registerEndpoint(ml);
    }

    private void unlearn(Message message) {
        String body = new String(message.getBody(), StandardCharsets.UTF_8);
        validator.requireValid(Contract.BUS_ENVELOPE, body);
        validator.requireValid(Contract.UNLEARN_REQUEST, json.readTree(body).get("payload").toString());
        BusEnvelope<UnlearnRequest> request = json.readValue(body, UNLEARN_ENVELOPE);
        String model = request.payload().model();

        if (stubProps.silentStores().contains(model)) {
            log.info("[stub] model {} stays silent (attempt {})", model, request.attempt());
            return;
        }
        UnlearnResult result;
        if (stubProps.failingModels().contains(model)) {
            result = new UnlearnResult(request.requestId(), model, UnlearnResult.Outcome.FAILED, null, null,
                    List.of(), null, null, "stub failure");
        } else {
            boolean leaky = stubProps.leakyModels().contains(model);
            result = new UnlearnResult(request.requestId(), model, UnlearnResult.Outcome.UNLEARNED, "STUB", false,
                    List.of(new UnlearnResult.Check("membership-inference", !leaky, leaky ? 0.81 : 0.50, 0.55)),
                    new UnlearnResult.Cost(0.0, 0.0), "stub:" + request.messageId(), null);
        }
        BusEnvelope<UnlearnResult> reply = new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                request.idempotencyKey() + ":result:" + request.attempt(), request.requestId(),
                BusEnvelope.Type.UNLEARN_RESULT, request.attempt(), Instant.now(), result);
        Message out = MessageBuilder.withBody(json.writeValueAsBytes(reply)).setContentType("application/json").build();
        rabbit.send(BusProperties.RESULTS_EXCHANGE, BusProperties.UNLEARN_RESULT_ROUTING_KEY, out);
        log.info("[stub] model {} replied {} (attempt {})", model, result.outcome(), request.attempt());
    }

    private void handle(Message message) {
        String body = new String(message.getBody(), StandardCharsets.UTF_8);
        validator.requireValid(Contract.BUS_ENVELOPE, body);
        validator.requireValid(Contract.STORE_DELETE_COMMAND, json.readTree(body).get("payload").toString());
        BusEnvelope<StoreDeleteCommand> command = json.readValue(body, COMMAND_ENVELOPE);
        String store = command.payload().store();

        if (stubProps.silentStores().contains(store)) {
            log.info("[stub] {} stays silent (attempt {})", store, command.attempt());
            return;
        }
        boolean fail = stubProps.failingStores().contains(store);
        StoreHandlerResult result = fail
                ? new StoreHandlerResult(command.requestId(), store, StoreHandlerResult.Outcome.FAILED, false,
                new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.NONE, false, List.of()), null, "stub failure")
                : new StoreHandlerResult(command.requestId(), store, StoreHandlerResult.Outcome.DELETED, true,
                new StoreHandlerResult.Scan(StoreHandlerResult.ScanMethod.CONTENT_HASH, true, List.of()),
                "stub:" + command.messageId(), null);
        BusEnvelope<StoreHandlerResult> reply = new BusEnvelope<>(BusEnvelope.VERSION, UUID.randomUUID(),
                command.idempotencyKey() + ":result:" + command.attempt(), command.requestId(),
                BusEnvelope.Type.STORE_RESULT, command.attempt(), Instant.now(), result);
        Message out = MessageBuilder.withBody(json.writeValueAsBytes(reply)).setContentType("application/json").build();
        rabbit.send(BusProperties.RESULTS_EXCHANGE, BusProperties.RESULTS_ROUTING_KEY, out);
        log.info("[stub] {} replied {} (attempt {})", store, result.outcome(), command.attempt());
    }
}
