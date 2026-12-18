package org.verifiabledeletion.api.config;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.verifiabledeletion.completion.CompletionRule;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.Pseudonymizer;

import java.time.Clock;

/**
 * Creates the objects from the plain-Java modules as Spring beans, so they can be injected.
 * They have no Spring annotations themselves on purpose: that keeps them easy to unit test.
 */
@Configuration(proxyBeanMethods = false)
public class ControlPlaneConfig {

    /** One clock for the whole app; tests replace it to move time without waiting. */
    @Bean
    Clock clock() {
        return Clock.systemUTC();
    }

    @Bean
    ContractValidator contractValidator() {
        return new ContractValidator();
    }

    @Bean
    CompletionRule completionRule() {
        return new CompletionRule();
    }

    @Bean
    Pseudonymizer pseudonymizer(DeletionProperties props) {
        return new Pseudonymizer(props.pseudonymSecret());
    }

    @Bean
    LineageService lineageService(JdbcClient jdbc, Pseudonymizer pseudonymizer) {
        return new LineageService(jdbc, pseudonymizer);
    }
}
