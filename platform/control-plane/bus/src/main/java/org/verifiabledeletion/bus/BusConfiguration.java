package org.verifiabledeletion.bus;

import org.springframework.amqp.core.Declarables;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.core.simple.JdbcClient;
import tools.jackson.databind.json.JsonMapper;

/** Registers the bus pieces as Spring beans. The api module imports this class. */
@Configuration(proxyBeanMethods = false)
@EnableConfigurationProperties(BusProperties.class)
public class BusConfiguration {

    @Bean
    Declarables busTopology(BusProperties props) {
        return BusTopology.declarables(props);
    }

    @Bean
    OutboxWriter outboxWriter(JdbcClient jdbc, JsonMapper json) {
        return new OutboxWriter(jdbc, json);
    }

    @Bean
    OutboxRelay outboxRelay(JdbcClient jdbc, RabbitTemplate rabbit, BusProperties props) {
        return new OutboxRelay(jdbc, rabbit, props);
    }
}
